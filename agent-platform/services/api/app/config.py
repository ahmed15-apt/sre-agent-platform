"""Configuration read once from environment variables.

Everything that changes between local, dev and prod lives here, so the same
image can run anywhere. Helm injects these as environment variables from a
ConfigMap (see charts/agent/templates/configmap.yaml).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, ""))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, ""))
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _csv(name: str) -> tuple[str, ...]:
    raw = os.environ.get(name, "")
    return tuple(part.strip() for part in raw.split(",") if part.strip())


@dataclass(frozen=True)
class Settings:
    service_name: str
    version: str
    environment: str
    log_level: str
    # Simulated business traffic used by /work.
    work_base_latency_ms: int
    work_latency_jitter: float
    work_error_rate: float
    work_max_latency_ms: int
    # Readiness dependency. If dependency_url is set, /readyz makes a real HTTP
    # call to it. Otherwise it reports a local switch that the admin endpoint
    # (dev only) can flip, so readiness failures can be demonstrated on a laptop.
    dependency_url: str | None
    dependency_timeout_s: float
    dependency_healthy: bool
    admin_enabled: bool
    # Redis is the queue and the counter store. Unset means "run without a
    # datastore", which is what the unit tests do.
    redis_url: str | None
    queue_key: str
    redis_timeout_s: float
    shutdown_grace_s: float
    # --- AIOps diagnosis (see app/diagnose/) -------------------------------
    # The agent reads cluster state and asks a model what is wrong. It cannot
    # write: the tool allowlist is closed in code and the Role is read-only.
    llm_provider: str
    llm_model: str
    llm_api_key: str
    llm_base_url: str
    llm_timeout_s: float
    diagnose_max_rounds: int
    diagnose_max_log_lines: int
    diagnose_timeout_s: float
    diagnose_cache_ttl_s: float
    diagnose_rate_limit_per_minute: int
    diagnose_namespaces: tuple[str, ...]
    diagnose_default_namespace: str
    diagnose_http_timeout_s: float
    kube_api_url: str
    kube_token_path: str
    kube_ca_path: str
    prometheus_url: str
    # --- the status page (see app/status.py) -------------------------------
    status_cache_seconds: float
    status_prometheus_timeout_s: float
    status_redis_timeout_s: float
    status_diagnoses_limit: int
    worker_heartbeat_key: str
    worker_heartbeat_ttl_s: int
    # The two SLO targets are a decision, not a measurement, so they are config.
    # They must match docs/SLO.md in agent-gitops or the page lies politely.
    slo_availability_target: float
    slo_latency_p95_ms: int


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(
        service_name=os.getenv("SERVICE_NAME", "agent-service"),
        version=os.getenv("SERVICE_VERSION", "0.1.0"),
        environment=os.getenv("ENVIRONMENT", "local"),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        work_base_latency_ms=_int("WORK_BASE_LATENCY_MS", 60),
        work_latency_jitter=_float("WORK_LATENCY_JITTER", 0.3),
        work_error_rate=_float("WORK_ERROR_RATE", 0.02),
        work_max_latency_ms=_int("WORK_MAX_LATENCY_MS", 5000),
        dependency_url=os.getenv("DEPENDENCY_URL") or None,
        dependency_timeout_s=_float("DEPENDENCY_TIMEOUT_S", 1.0),
        dependency_healthy=_bool("DEPENDENCY_HEALTHY", True),
        admin_enabled=_bool("ADMIN_ENABLED", False),
        redis_url=os.getenv("REDIS_URL") or None,
        queue_key=os.getenv("QUEUE_KEY", "jobs"),
        redis_timeout_s=_float("REDIS_TIMEOUT_S", 1.0),
        shutdown_grace_s=_float("SHUTDOWN_GRACE_S", 5.0),
        llm_provider=os.getenv("LLM_PROVIDER", "mock").strip().lower(),
        llm_model=os.getenv("LLM_MODEL", "").strip(),
        # Read from the environment only. It is never logged, never returned, and
        # never written to a file. In the cluster it arrives from the Secret that
        # the Deployment mounts with envFrom.
        llm_api_key=os.getenv("LLM_API_KEY", "").strip(),
        llm_base_url=os.getenv("LLM_BASE_URL", "").strip(),
        llm_timeout_s=_float("LLM_TIMEOUT_S", 30.0),
        diagnose_max_rounds=_int("DIAGNOSE_MAX_ROUNDS", 4),
        diagnose_max_log_lines=_int("DIAGNOSE_MAX_LOG_LINES", 200),
        diagnose_timeout_s=_float("DIAGNOSE_TIMEOUT_S", 45.0),
        diagnose_cache_ttl_s=_float("DIAGNOSE_CACHE_TTL_S", 60.0),
        diagnose_rate_limit_per_minute=_int("DIAGNOSE_RATE_LIMIT_PER_MINUTE", 6),
        diagnose_namespaces=_csv("DIAGNOSE_NAMESPACES"),
        diagnose_default_namespace=os.getenv("DIAGNOSE_DEFAULT_NAMESPACE", "").strip(),
        diagnose_http_timeout_s=_float("DIAGNOSE_HTTP_TIMEOUT_S", 10.0),
        kube_api_url=os.getenv("KUBE_API_URL", "https://kubernetes.default.svc"),
        kube_token_path=os.getenv(
            "KUBE_TOKEN_PATH", "/var/run/secrets/kubernetes.io/serviceaccount/token"
        ),
        kube_ca_path=os.getenv("KUBE_CA_PATH", "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"),
        prometheus_url=os.getenv("PROMETHEUS_URL", "").strip(),
        status_cache_seconds=_float("STATUS_CACHE_SECONDS", 2.0),
        status_prometheus_timeout_s=_float("STATUS_PROMETHEUS_TIMEOUT_S", 1.5),
        status_redis_timeout_s=_float("STATUS_REDIS_TIMEOUT_S", 0.5),
        status_diagnoses_limit=_int("STATUS_DIAGNOSES_LIMIT", 5),
        worker_heartbeat_key=os.getenv("WORKER_HEARTBEAT_KEY", "worker:heartbeat"),
        worker_heartbeat_ttl_s=_int("WORKER_HEARTBEAT_TTL_S", 30),
        slo_availability_target=_float("SLO_AVAILABILITY_TARGET", 0.995),
        slo_latency_p95_ms=_int("SLO_LATENCY_P95_MS", 300),
    )
