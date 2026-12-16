"""GET /status: everything the status page needs, in one cheap call.

The page refreshes every 5 seconds, so this endpoint has three jobs and a half:

1. **Be cheap.** Every number is either a direct read (a Redis PING, a heartbeat
   key) or one PromQL instant query. The whole payload is cached for a couple of
   seconds, so a hundred browsers on a five-second refresh still cost about one
   Prometheus query per two seconds.
2. **Never fail.** A status page that returns 500 is a status page that shows
   nothing. Every source is optional: if Prometheus is down, the numbers it owns
   come back as `null` and the page renders them as "unknown" instead of
   inventing a zero. `sources` says which inputs answered.
3. **Say what it knows.** `status` is derived from the same fields the page
   displays, by a rule written down in the README, not by vibes.

What is real here, and what is not: the API's own health is a fact (it is
answering this request), Redis is a real PING, the worker is a heartbeat the
worker writes into Redis, and the traffic and SLO numbers come from the same
Prometheus the alerts run on. Nothing is simulated, and nothing is hardcoded
except the two SLO targets, which come from configuration because they are a
decision rather than a measurement.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable

import httpx
from pydantic import BaseModel, Field

from .config import Settings

# Prometheus labels. The ServiceMonitor names the job after the service, so
# these are the values in the cluster. They are constants rather than settings
# because a wrong one shows up immediately as "unknown" on the page.
API_JOB = 'job="api"'
WEB_JOB = 'job="web"'
TRAFFIC_WINDOW = "5m"
SLO_WINDOW = "6h"

QUERY_REQUEST_RATE = f"sum(rate(http_requests_total{{{API_JOB}}}[{TRAFFIC_WINDOW}]))"
QUERY_ERROR_RATE = f'sum(rate(http_requests_total{{{API_JOB},status=~"5.."}}[{TRAFFIC_WINDOW}]))'
QUERY_P95 = (
    "histogram_quantile(0.95, sum by (le) "
    f"(rate(http_request_duration_seconds_bucket{{{API_JOB}}}[{TRAFFIC_WINDOW}])))"
)
QUERY_AVAILABILITY = (
    f'sum(rate(http_requests_total{{{API_JOB},status!~"5.."}}[{SLO_WINDOW}]))'
    f" / sum(rate(http_requests_total{{{API_JOB}}}[{SLO_WINDOW}]))"
)
QUERY_WEB_UP = f"up{{{WEB_JOB}}}"
QUERY_WORKER_UP = 'up{job="worker"}'


class ServiceState(str, Enum):
    up = "up"
    degraded = "degraded"
    down = "down"
    unknown = "unknown"


class ServiceHealth(BaseModel):
    name: str
    state: ServiceState
    detail: str


class Traffic(BaseModel):
    window: str = TRAFFIC_WINDOW
    request_rate_per_second: float | None = None
    error_rate: float | None = None
    p95_latency_ms: float | None = None


class Slo(BaseModel):
    window: str = SLO_WINDOW
    availability: float | None = None
    target: float = 0.995
    error_budget_remaining: float | None = None
    p95_latency_ms: float | None = None
    p95_target_ms: int = 300


class DiagnosisSummary(BaseModel):
    severity: str
    summary: str
    at: datetime
    namespace: str | None = None
    # True when the diagnosis came from the mock provider. The page labels those
    # rows and the status rule ignores them: fixture output must never make a
    # healthy platform look broken.
    sample: bool = False
    affected: list[str] = Field(default_factory=list)


class StatusResponse(BaseModel):
    generated_at: datetime
    status: str = Field(description="operational | degraded | down")
    services: list[ServiceHealth]
    traffic: Traffic
    slo: Slo
    diagnoses: list[DiagnosisSummary] = Field(default_factory=list)
    sources: dict[str, str] = Field(default_factory=dict)
    cache_seconds: float = 0.0


def _as_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN, which is what Prometheus returns for 0/0
        return None
    return number


class StatusCollector:
    """Builds the payload and holds the short cache.

    One instance per process, created in the app's lifespan with the same
    dependency state the readiness probe uses, so there is one Redis client and
    one source of truth for "is the datastore up".
    """

    def __init__(
        self,
        settings: Settings,
        dependency: Any,
        recent_diagnoses: Callable[[int], list[dict[str, Any]]] | None = None,
    ) -> None:
        self.settings = settings
        self.dependency = dependency
        self.recent_diagnoses = recent_diagnoses
        self._cache: StatusResponse | None = None
        self._expires_at = 0.0
        self._lock = asyncio.Lock()

    # -- public ------------------------------------------------------------
    async def get(self) -> StatusResponse:
        if self._cache is not None and time.monotonic() < self._expires_at:
            return self._cache
        async with self._lock:
            # Re-check inside the lock: ten browsers waking at the same second
            # must produce one refresh, not ten.
            if self._cache is not None and time.monotonic() < self._expires_at:
                return self._cache
            payload = await self._build()
            self._cache = payload
            self._expires_at = time.monotonic() + max(0.0, self.settings.status_cache_seconds)
            return payload

    def invalidate(self) -> None:
        self._expires_at = 0.0

    # -- sources -----------------------------------------------------------
    async def _prometheus_scalar(self, client: httpx.AsyncClient, query: str) -> float | None:
        try:
            resp = await client.get(
                f"{self.settings.prometheus_url}/api/v1/query",
                params={"query": query},
                timeout=self.settings.status_prometheus_timeout_s,
            )
            if resp.status_code >= 400:
                return None
            body = resp.json()
            if body.get("status") != "success":
                return None
            result = body.get("data", {}).get("result") or []
            if not result:
                return None
            return _as_float(result[0].get("value", [None, None])[1])
        except (httpx.HTTPError, ValueError, KeyError, IndexError):
            return None

    async def _redis_health(self) -> tuple[ServiceState, str, dict[str, Any]]:
        client = getattr(self.dependency, "redis", None)
        if client is None:
            return ServiceState.unknown, "no datastore configured", {"redis": "not configured"}
        try:
            pong = await asyncio.wait_for(client.ping(), timeout=self.settings.status_redis_timeout_s)
        except Exception as exc:  # noqa: BLE001 - reported below as a failed check
            return ServiceState.down, f"PING failed: {type(exc).__name__}", {"redis": "unavailable"}
        if pong:
            return ServiceState.up, "PING answered", {"redis": "ok"}
        return ServiceState.down, "PING returned nothing", {"redis": "unavailable"}

    async def _worker_health(self, redis_client: Any, redis_up: bool) -> tuple[ServiceState, str, str]:
        """The worker writes a key with a TTL on every loop iteration.

        That is the only cross-process signal available without Prometheus, and
        it is a better one than a scrape: it means "the loop is turning", not
        "the process is up".
        """
        if not redis_up or redis_client is None:
            return ServiceState.unknown, "no datastore to read a heartbeat from", "unavailable"
        key = self.settings.worker_heartbeat_key
        try:
            raw = await asyncio.wait_for(
                redis_client.get(key), timeout=self.settings.status_redis_timeout_s
            )
        except Exception:  # noqa: BLE001
            return ServiceState.unknown, "heartbeat read failed", "unavailable"
        if raw is None:
            return ServiceState.down, "no heartbeat key: the worker is not running", "heartbeat"
        age = max(0.0, time.time() - float(raw))
        ttl = self.settings.worker_heartbeat_ttl_s
        if age <= ttl:
            return ServiceState.up, f"heartbeat {int(age)}s ago", "heartbeat"
        if age <= ttl * 3:
            return ServiceState.degraded, f"last heartbeat {int(age)}s ago", "heartbeat"
        return ServiceState.down, f"last heartbeat {int(age)}s ago", "heartbeat"

    # -- assembly ----------------------------------------------------------
    async def _build(self) -> StatusResponse:
        redis_state, redis_detail, sources = await self._redis_health()
        redis_client = getattr(self.dependency, "redis", None)

        worker_state, worker_detail, worker_source = await self._worker_health(
            redis_client, redis_state is ServiceState.up
        )
        sources["worker"] = worker_source

        traffic = Traffic()
        slo = Slo(
            target=self.settings.slo_availability_target,
            p95_target_ms=self.settings.slo_latency_p95_ms,
        )
        web_state, web_detail = ServiceState.unknown, "no metrics source"

        if self.settings.prometheus_url:
            async with httpx.AsyncClient() as client:
                request_rate, error_rate, p95, availability, web_up, worker_up = await asyncio.gather(
                    self._prometheus_scalar(client, QUERY_REQUEST_RATE),
                    self._prometheus_scalar(client, QUERY_ERROR_RATE),
                    self._prometheus_scalar(client, QUERY_P95),
                    self._prometheus_scalar(client, QUERY_AVAILABILITY),
                    self._prometheus_scalar(client, QUERY_WEB_UP),
                    self._prometheus_scalar(client, QUERY_WORKER_UP),
                )
            answered = any(v is not None for v in (request_rate, error_rate, p95, availability, web_up))
            sources["prometheus"] = "ok" if answered else "unavailable"

            traffic.request_rate_per_second = request_rate
            if request_rate is not None and request_rate > 0:
                # A missing 5xx series means "no errors in this window", not
                # "unknown": Prometheus returns an empty result for a sum over a
                # label value that has never existed. Only a missing request
                # rate makes the ratio genuinely unknowable.
                traffic.error_rate = min(1.0, (error_rate or 0.0) / request_rate)
            traffic.p95_latency_ms = None if p95 is None else round(p95 * 1000, 1)
            slo.availability = None if availability is None else round(availability, 6)
            slo.p95_latency_ms = traffic.p95_latency_ms

            if slo.availability is not None:
                allowed = max(1e-9, 1.0 - slo.target)
                consumed = (1.0 - slo.availability) / allowed
                slo.error_budget_remaining = round(min(1.0, max(0.0, 1.0 - consumed)), 4)

            if web_up is not None:
                web_state = ServiceState.up if web_up >= 1 else ServiceState.down
                web_detail = "scrape succeeded" if web_up >= 1 else "scrape failing"

            # Prometheus is the better worker signal when the heartbeat is silent:
            # a worker that is up but has never written a heartbeat is still down
            # for the purposes of this page, so this only upgrades "unknown".
            if worker_state is ServiceState.unknown and worker_up is not None:
                worker_state = ServiceState.up if worker_up >= 1 else ServiceState.down
                worker_detail = "scrape succeeded" if worker_up >= 1 else "scrape failing"
                sources["worker"] = "prometheus"
        else:
            sources["prometheus"] = "not configured"

        diagnoses: list[DiagnosisSummary] = []
        if self.recent_diagnoses is not None:
            for item in self.recent_diagnoses(self.settings.status_diagnoses_limit):
                try:
                    diagnoses.append(DiagnosisSummary.model_validate(item))
                except Exception:  # noqa: BLE001 - a bad buffer entry must not blank the page
                    continue

        services = [
            ServiceHealth(name="web", state=web_state, detail=web_detail),
            ServiceHealth(name="api", state=ServiceState.up, detail="answering this request"),
            ServiceHealth(name="redis", state=redis_state, detail=redis_detail),
            ServiceHealth(name="worker", state=worker_state, detail=worker_detail),
        ]
        # A real diagnosis that names a service overrides what the probes and
        # scrapes say about it. The page cannot show a node as up while a row
        # below it says that node is broken.
        self._apply_diagnoses(services, diagnoses)

        return StatusResponse(
            generated_at=datetime.now(timezone.utc),
            status=self._overall(services, traffic, slo, diagnoses),
            services=services,
            traffic=traffic,
            slo=slo,
            diagnoses=diagnoses,
            sources=sources,
            cache_seconds=self.settings.status_cache_seconds,
        )

    @staticmethod
    def _apply_diagnoses(services: list[ServiceHealth], diagnoses: list[DiagnosisSummary]) -> None:
        """Downgrade a node that a real diagnosis says is unwell.

        Only non-sample diagnoses do this. A mock diagnosis is fixture output,
        and letting it repaint the topology would be the page inventing an
        incident.
        """
        by_name = {service.name: service for service in services}
        rank = {ServiceState.up: 0, ServiceState.degraded: 1, ServiceState.down: 2}
        for diagnosis in diagnoses:
            if diagnosis.sample:
                continue
            if diagnosis.severity not in {"critical", "warning"}:
                continue
            wanted = ServiceState.down if diagnosis.severity == "critical" else ServiceState.degraded
            for name in diagnosis.affected:
                service = by_name.get(name)
                if service is None:
                    continue
                if rank[wanted] > rank[service.state]:
                    service.state = wanted
                    service.detail = f"diagnosis: {diagnosis.summary[:80]}"

    @staticmethod
    def _overall(
        services: list[ServiceHealth],
        traffic: Traffic,
        slo: Slo,
        diagnoses: list[DiagnosisSummary] | None = None,
    ) -> str:
        """The rule behind the pill, in one place.

        down      the tier that serves this page is down (web or api)
        degraded  anything else is down or degraded, a real diagnosis found
                  something, or a signal is off target
        operational  everything up, nothing diagnosed, inside its objective

        A mock diagnosis is ignored here on purpose: it is fixture output, and
        a status pill that reacts to it would be reporting an incident that
        never happened.
        """
        by_name = {service.name: service.state for service in services}
        if by_name.get("api") in {ServiceState.down, ServiceState.unknown}:
            return "down"
        if by_name.get("web") is ServiceState.down:
            return "down"
        if any(state in {ServiceState.down, ServiceState.degraded} for state in by_name.values()):
            return "degraded"
        if any(
            d.severity in {"critical", "warning"} for d in (diagnoses or []) if not d.sample
        ):
            # A real diagnosis about something that is not one of the four
            # services (a node condition, a certificate) still counts.
            return "degraded"
        if by_name.get("web") is ServiceState.unknown:
            # No metrics source: the page cannot claim the platform is healthy.
            return "degraded"
        if traffic.error_rate is not None and traffic.error_rate > 0.01:
            return "degraded"
        if traffic.p95_latency_ms is not None and traffic.p95_latency_ms > slo.p95_target_ms:
            return "degraded"
        if slo.error_budget_remaining is not None and slo.error_budget_remaining < 0.25:
            return "degraded"
        return "operational"
