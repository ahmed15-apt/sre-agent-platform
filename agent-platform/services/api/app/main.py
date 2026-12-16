"""agent-service: a small FastAPI service used as the SRE practice workload.

Endpoints
  GET /healthz   liveness: cheap, no dependencies, never fails while the
                 process is alive. Kubernetes restarts the pod if this fails.
  GET /readyz    readiness: checks dependencies. Kubernetes stops sending
                 traffic if this fails, without restarting the pod.
  GET /metrics   Prometheus exposition.
  GET /work      simulated business traffic with configurable latency and
                 error rate, so the SLIs and error budgets mean something.
  GET /          service identity (handy for `kubectl port-forward` checks).
  POST /_admin/dependency  dev only: flip the simulated dependency so you can
                 watch readiness fail and the burn-rate alerts fire.
  POST /diagnose  read-only AIOps diagnosis: reads cluster state, asks a model
                 what is wrong, returns a structured answer with evidence.
  GET /diagnose/health  the rule-based scan only: no model, no API key.
  GET /status    one cheap, cached payload for the status page: per-service
                 health, traffic, the availability SLO and recent diagnoses.
"""

from __future__ import annotations

import asyncio
import random
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
import redis.asyncio as redis
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from starlette.concurrency import run_in_threadpool

from .config import Settings, get_settings
from .diagnose.agent import (
    DiagnoseTimeout,
    InvalidOutput,
    NamespaceNotAllowed,
    RateLimited,
)
from .diagnose.cluster import ClusterError
from .diagnose.factory import build_engine
from .diagnose.models import DiagnoseRequest, DiagnoseResponse, ScanResponse
from .diagnose.providers import ProviderError
from .status import StatusCollector, StatusResponse
from .logging_setup import log_event, request_id_var, setup_logging
from .metrics import (
    READY,
    REQUEST_COUNT,
    REQUEST_LATENCY,
    REQUESTS_IN_FLIGHT,
    WORK_IN_PROGRESS,
    WORK_LATENCY,
    WORK_TOTAL,
    WORK_UNITS,
    init_build_info,
)

settings: Settings = get_settings()
setup_logging(settings.log_level)

import logging  # noqa: E402  (after setup_logging so the root handler exists)

access_log = logging.getLogger("agent.access")
app_log = logging.getLogger("agent.app")


@dataclass
class DependencyState:
    """State behind /readyz.

    `redis` is a real client when REDIS_URL is set; the simulated switch exists
    so the readiness path can be demonstrated on a laptop without a datastore.
    """

    url: str | None
    healthy: bool
    redis: object | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_build_info(settings.version, settings.environment)
    app.state.started_at = time.time()
    app.state.shutting_down = False
    redis_client = None
    if settings.redis_url:
        redis_client = redis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_timeout=settings.redis_timeout_s,
            socket_connect_timeout=settings.redis_timeout_s,
        )
    # Built once. A bad provider key or a missing token degrades the diagnosis
    # endpoints to a clear error instead of stopping the service (see factory.py).
    app.state.diagnose = build_engine(settings)
    app.state.dependency = DependencyState(
        url=settings.dependency_url,
        healthy=settings.dependency_healthy,
        redis=redis_client,
    )
    # One collector per process. It holds the 2-second cache, so a page on a
    # five-second refresh costs about one Prometheus query per two seconds.
    app.state.status = StatusCollector(
        settings,
        dependency=app.state.dependency,
        recent_diagnoses=getattr(app.state.diagnose, "recent_diagnoses", None),
    )
    log_event(
        app_log,
        "service_started",
        version=settings.version,
        environment=settings.environment,
        dependency_url=settings.dependency_url,
        redis=bool(settings.redis_url),
    )
    yield
    app.state.shutting_down = True
    if app.state.dependency.redis is not None:
        await app.state.dependency.redis.aclose()
    log_event(app_log, "service_stopping", grace_s=settings.shutdown_grace_s)
    # Give the load balancer time to notice the failing readiness probe before
    # the process exits. Without this, a rolling update drops requests.
    await asyncio.sleep(settings.shutdown_grace_s)


app = FastAPI(
    title="agent-service",
    version=settings.version,
    description="SRE practice workload: golden signals, SLOs and error budgets.",
    lifespan=lifespan,
    docs_url="/docs",
    openapi_url="/openapi.json",
)


@app.middleware("http")
async def observe(request: Request, call_next):
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
    request_id_var.set(request_id)
    path = request.url.path
    if path == "/metrics":
        # Never instrument the scrape endpoint: it would add its own traffic to
        # the SLI and skew every latency percentile.
        return await call_next(request)

    REQUESTS_IN_FLIGHT.inc()
    started = time.perf_counter()
    status_code = 500
    try:
        response: Response = await call_next(request)
        status_code = response.status_code
        response.headers["x-request-id"] = request_id
        return response
    except Exception:
        access_log.exception("request_failed", extra={"fields": {"event": "request_failed"}})
        raise
    finally:
        REQUESTS_IN_FLIGHT.dec()
        duration = time.perf_counter() - started
        route = getattr(request.scope.get("route"), "path", None) or "unmatched"
        REQUEST_COUNT.labels(route=route, method=request.method, status=str(status_code)).inc()
        REQUEST_LATENCY.labels(route=route, method=request.method).observe(duration)
        log_event(
            access_log,
            "request",
            route=route,
            method=request.method,
            status=status_code,
            duration_ms=round(duration * 1000, 2),
            path=path,
            user_agent=request.headers.get("user-agent", ""),
        )


@app.get("/", include_in_schema=False)
async def root() -> dict:
    return {
        "service": settings.service_name,
        "version": settings.version,
        "environment": settings.environment,
        "docs": "/docs",
        "metrics": "/metrics",
    }


@app.get("/healthz", tags=["probes"])
async def healthz() -> dict:
    """Liveness. Deliberately does no I/O: a dependency outage must not cause a
    restart storm, it must remove the pod from the load balancer instead."""
    return {"status": "ok", "uptime_s": round(time.time() - app.state.started_at, 3)}


async def _check_redis() -> dict | None:
    dep: DependencyState = app.state.dependency
    if dep.redis is None:
        return None
    try:
        pong = await dep.redis.ping()
        return {"name": "redis", "ok": bool(pong), "detail": "PING"}
    except Exception as exc:  # noqa: BLE001 - reported, not swallowed
        return {"name": "redis", "ok": False, "detail": f"{type(exc).__name__}: {exc}"}


async def _check_dependency() -> dict:
    dep: DependencyState = app.state.dependency
    if dep.url:
        try:
            async with httpx.AsyncClient(timeout=settings.dependency_timeout_s) as client:
                resp = await client.get(dep.url)
            ok = resp.status_code < 400
            return {"name": "dependency", "ok": ok, "detail": f"GET {dep.url} -> {resp.status_code}"}
        except Exception as exc:  # noqa: BLE001 - reported, not swallowed
            return {"name": "dependency", "ok": False, "detail": f"{type(exc).__name__}: {exc}"}
    return {
        "name": "dependency",
        "ok": dep.healthy,
        "detail": "simulated dependency" if not dep.healthy else "simulated dependency healthy",
    }


@app.get("/readyz", tags=["probes"])
async def readyz() -> JSONResponse:
    """Readiness. Fails while shutting down, or when a dependency is down."""
    checks = []
    if getattr(app.state, "shutting_down", False):
        checks.append({"name": "shutdown", "ok": False, "detail": "draining"})
    checks.append(await _check_dependency())
    redis_check = await _check_redis()
    if redis_check is not None:
        checks.append(redis_check)
    ok = all(c["ok"] for c in checks)
    READY.set(1 if ok else 0)
    body = {"status": "ok" if ok else "degraded", "checks": checks}
    if not ok:
        log_event(app_log, "readiness_failed", level=logging.WARNING, checks=checks)
    return JSONResponse(status_code=200 if ok else 503, content=body)


@app.get("/metrics", include_in_schema=False)
async def metrics() -> Response:
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/work", tags=["work"])
async def work(
    latency_ms: int | None = Query(None, ge=0, le=settings.work_max_latency_ms),
    error_rate: float | None = Query(None, ge=0.0, le=1.0),
    fail: bool = Query(False, description="Force a failure, for demos."),
    units: int = Query(1, ge=1, le=100),
) -> dict:
    """Simulated business work.

    Latency and error rate are both configurable per request (handy for
    load-testing and alert demos) and default to the environment settings.
    """
    base_ms = settings.work_base_latency_ms if latency_ms is None else latency_ms
    rate = settings.work_error_rate if error_rate is None else error_rate
    jitter = 1.0 + random.uniform(-settings.work_latency_jitter, settings.work_latency_jitter)
    simulated_ms = max(0, int(base_ms * jitter))

    work_id = uuid.uuid4().hex[:12]
    dep: DependencyState = app.state.dependency
    queued = False
    if dep.redis is not None:
        try:
            # LPUSH is O(1); the worker BLPOPs from the other end. The API never
            # waits for the worker: that decoupling is the whole point of a queue.
            await dep.redis.lpush(settings.queue_key, work_id)
            queued = True
        except Exception as exc:  # noqa: BLE001
            log_event(app_log, "queue_push_failed", level=logging.WARNING, error=str(exc))
    WORK_IN_PROGRESS.inc()
    started = time.perf_counter()
    try:
        await asyncio.sleep(simulated_ms / 1000.0)
        failed = fail or random.random() < rate
        elapsed = time.perf_counter() - started
        outcome = "error" if failed else "success"
        WORK_TOTAL.labels(outcome=outcome).inc()
        WORK_UNITS.labels(outcome=outcome).inc(units)
        WORK_LATENCY.labels(outcome=outcome).observe(elapsed)
        log_event(
            app_log,
            "work_completed",
            work_id=work_id,
            outcome=outcome,
            units=units,
            simulated_latency_ms=simulated_ms,
            duration_ms=round(elapsed * 1000, 2),
        )
        if failed:
            # A 5xx is what the availability SLI counts. Do not return a 200
            # with an error body: the SLO would then be blind to it.
            raise HTTPException(
                status_code=500,
                detail={"work_id": work_id, "error": "simulated_work_failure"},
            )
        return {
            "work_id": work_id,
            "outcome": outcome,
            "units": units,
            "simulated_latency_ms": simulated_ms,
            "duration_ms": round(elapsed * 1000, 2),
            "queued": queued,
        }
    finally:
        WORK_IN_PROGRESS.dec()


@app.post("/_admin/dependency", include_in_schema=False)
async def set_dependency(healthy: bool = Query(...)) -> PlainTextResponse:
    """Dev-only switch used to demonstrate readiness failures and burn-rate
    alerts. Disabled unless ADMIN_ENABLED=true."""
    if not settings.admin_enabled:
        raise HTTPException(status_code=404, detail="Not Found")
    app.state.dependency.healthy = healthy
    log_event(app_log, "dependency_switched", level=logging.WARNING, healthy=healthy)
    return PlainTextResponse(f"dependency healthy={healthy}\n")


def _engine():
    engine = getattr(app.state, "diagnose", None)
    if engine is None:
        raise HTTPException(
            status_code=503,
            detail="the diagnosis engine is not initialised; the api did not finish starting",
        )
    return engine


@app.post("/diagnose", response_model=DiagnoseResponse, tags=["aiops"])
async def diagnose(request: DiagnoseRequest) -> DiagnoseResponse:
    """Ask the agent what is wrong in a namespace.

    The whole diagnosis runs in a worker thread: it makes several network calls
    and can take tens of seconds, and blocking the event loop for that would
    stall every other request on this pod, including /healthz.
    """
    engine = _engine()
    try:
        return await run_in_threadpool(engine.run, request.namespace, request.question)
    except RateLimited as exc:
        raise HTTPException(
            status_code=429,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after)},
        ) from exc
    except NamespaceNotAllowed as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except DiagnoseTimeout as exc:
        # 504: this service did not finish in time, and the caller may retry.
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except (InvalidOutput, ProviderError) as exc:
        # 502: the model provider is the upstream that failed, not the caller.
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ClusterError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/diagnose/health", response_model=ScanResponse, tags=["aiops"])
async def diagnose_health(namespace: str | None = Query(None, max_length=63)) -> ScanResponse:
    """A fast, deterministic scan. No model, no key, no cost.

    This is the endpoint to point a monitor at. It answers in milliseconds and
    reports the same rule-based findings the full diagnosis starts from.
    """
    engine = _engine()
    try:
        return await run_in_threadpool(engine.health, namespace)
    except NamespaceNotAllowed as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ClusterError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/status", response_model=StatusResponse, tags=["status"])
async def status(response: Response) -> StatusResponse:
    """Everything the status page needs, in one call.

    Always 200, even when nothing works: the page turns missing numbers into
    "unknown" and a 500 would only give it a blank screen. The payload is cached
    for a couple of seconds inside this process.
    """
    collector = getattr(app.state, "status", None)
    if collector is None:
        raise HTTPException(
            status_code=503,
            detail="the status collector is not initialised; the api did not finish starting",
        )
    payload = await collector.get()
    # The browser must not cache it; the process-level cache is the only one.
    response.headers["Cache-Control"] = "no-store"
    return payload
