"""worker: consumes jobs from Redis and exports metrics on its own port.

A worker is a different shape of workload from an API: nothing calls it, so
there is no request rate, no latency SLI and no readiness gate on traffic. What
matters is how far behind it is, which is why its SLI is queue depth and its
health signal is "am I keeping up", not "am I reachable".
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import signal
import sys
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import redis.asyncio as redis
from prometheus_client import Counter, Gauge, Histogram, start_http_server

LOG = logging.getLogger("worker")

JOBS_PROCESSED = Counter(
    "worker_jobs_processed_total",
    "Jobs consumed from the queue, by outcome.",
    ["outcome"],
)
JOB_DURATION = Histogram(
    "worker_job_duration_seconds",
    "Time spent processing one job.",
    ["outcome"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)
QUEUE_DEPTH = Gauge(
    "worker_queue_depth",
    "Jobs waiting in the Redis list. This is the SLI: it is how far behind we are.",
)
REDIS_UP = Gauge("worker_redis_up", "1 when the last Redis operation succeeded.")
LAST_SUCCESS = Gauge(
    "worker_last_success_timestamp_seconds",
    "Unix time of the last successfully processed job.",
)
BUILD_INFO = Gauge("worker_build_info", "Always 1.", ["version", "environment"])


@dataclass
class Settings:
    redis_url: str
    queue_key: str = "jobs"
    process_ms: int = 250
    error_rate: float = 0.02
    metrics_port: int = 9100
    health_port: int = 8081
    # The heartbeat is how the status page knows the loop is turning, not just
    # that the process exists. A key with a TTL disappears on its own, so a
    # killed worker looks dead without anyone having to clean up after it.
    heartbeat_key: str = "worker:heartbeat"
    heartbeat_ttl_s: int = 30
    version: str = "0.1.0"
    environment: str = "local"

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            redis_url=os.getenv("REDIS_URL", "redis://localhost:6379/0"),
            queue_key=os.getenv("QUEUE_KEY", "jobs"),
            process_ms=int(os.getenv("WORKER_PROCESS_MS", "250")),
            error_rate=float(os.getenv("WORKER_ERROR_RATE", "0.02")),
            metrics_port=int(os.getenv("METRICS_PORT", "9100")),
            health_port=int(os.getenv("HEALTH_PORT", "8081")),
            heartbeat_key=os.getenv("WORKER_HEARTBEAT_KEY", "worker:heartbeat"),
            heartbeat_ttl_s=int(os.getenv("WORKER_HEARTBEAT_TTL_S", "30")),
            version=os.getenv("SERVICE_VERSION", "0.1.0"),
            environment=os.getenv("ENVIRONMENT", "local"),
        )


@dataclass
class State:
    """What the health endpoints need to know, updated by the main loop."""

    redis_ok: bool = False
    last_ok: float = 0.0
    stopping: bool = False
    processed: int = 0
    failures: int = 0
    extra: dict = field(default_factory=dict)


class Worker:
    def __init__(self, settings: Settings, client, state: State):
        self.settings = settings
        self.client = client
        self.state = state

    async def process(self, job_id: str) -> str:
        """One job. Split out from the loop so it can be tested without Redis."""
        started = time.perf_counter()
        try:
            # The simulated work. In a real worker this is the actual task.
            await asyncio.sleep(self.settings.process_ms / 1000.0)
            if random.random() < self.settings.error_rate:
                raise RuntimeError("simulated job failure")
            await self.client.hincrby("worker:stats", "processed", 1)
            outcome = "success"
        except Exception as exc:  # noqa: BLE001 - counted, logged, not swallowed
            outcome = "error"
            self.state.failures += 1
            LOG.warning(json.dumps({"event": "job_failed", "job_id": job_id, "error": str(exc)}))
        finally:
            JOB_DURATION.labels(outcome=outcome).observe(time.perf_counter() - started)
            JOBS_PROCESSED.labels(outcome=outcome).inc()
        if outcome == "success":
            self.state.processed += 1
            self.state.last_ok = time.time()
            LAST_SUCCESS.set(self.state.last_ok)
        return outcome

    async def tick(self) -> str | None:
        """One loop iteration: take one job, update the depth gauge."""
        try:
            item = await self.client.blpop(self.settings.queue_key, timeout=2)
            REDIS_UP.set(1)
            self.state.redis_ok = True
            QUEUE_DEPTH.set(float(await self.client.llen(self.settings.queue_key)))
            # Written on every iteration, including the empty ones: an idle
            # worker that is polling correctly is healthy, and this is the only
            # thing that distinguishes it from a dead one.
            await self.client.set(
                self.settings.heartbeat_key,
                int(time.time()),
                ex=self.settings.heartbeat_ttl_s,
            )
        except Exception as exc:  # noqa: BLE001
            REDIS_UP.set(0)
            self.state.redis_ok = False
            LOG.error(json.dumps({"event": "redis_error", "error": str(exc)}))
            await asyncio.sleep(1)
            return None
        if item is None:
            return None
        job_id = item[1]
        return await self.process(job_id)


def start_health_server(settings: Settings, state: State) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - the http.server API
            if self.path == "/healthz":
                self._reply(200, {"status": "ok"})
            elif self.path == "/readyz":
                # Ready means "Redis works and I processed something recently".
                # A worker that is up but not consuming is not ready, it is stuck.
                fresh = (time.time() - state.last_ok) < 300 or state.processed == 0
                ok = state.redis_ok and fresh
                self._reply(200 if ok else 503, {
                    "status": "ok" if ok else "degraded",
                    "redis_ok": state.redis_ok,
                    "processed": state.processed,
                    "failures": state.failures,
                })
            else:
                self._reply(404, {"error": "not found"})

        def _reply(self, code: int, body: dict) -> None:
            payload = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):  # silence the default access log
            return

    server = ThreadingHTTPServer(("0.0.0.0", settings.health_port), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    return server


async def main() -> int:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        stream=sys.stdout,
        format='{"ts":"%(asctime)s","level":"%(levelname)s","logger":"%(name)s","msg":"%(message)s"}',
    )
    settings = Settings.from_env()
    state = State()
    BUILD_INFO.labels(version=settings.version, environment=settings.environment).set(1)
    start_http_server(settings.metrics_port)
    start_health_server(settings, state)

    client = redis.from_url(settings.redis_url, decode_responses=True)
    worker = Worker(settings, client, state)

    def _stop(*_):
        state.stopping = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    LOG.info(json.dumps({"event": "worker_started", "queue": settings.queue_key,
                         "version": settings.version, "environment": settings.environment}))
    while not state.stopping:
        await worker.tick()

    LOG.info(json.dumps({"event": "worker_stopping", "processed": state.processed}))
    await client.aclose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
