"""Build the engine from settings, without ever crashing the api on startup.

A missing API key, a missing ServiceAccount token, or a typo in LLM_PROVIDER
must not take down the service that also serves /healthz, /readyz and /work. Each
piece degrades to something that answers with a clear error instead:

- no provider        -> /diagnose returns 502 with the reason, /diagnose/health still works
- no cluster access  -> both diagnose endpoints return 503 with the reason
- provider=mock      -> the fixture cluster, so the whole thing runs with nothing
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from .agent import DiagnosisEngine
from .cluster import ClusterClient, ClusterError, InClusterClient, MockClusterClient
from .providers import Provider, ProviderError, build_provider

log = logging.getLogger("agent.diagnose")

SA_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")


class UnavailableCluster:
    """Satisfies the ClusterClient protocol and fails every read with one message."""

    def __init__(self, message: str) -> None:
        self.message = message

    def list_pods(self, namespace: str) -> Any:
        raise ClusterError(self.message)

    def get_pod(self, namespace: str, name: str) -> Any:
        raise ClusterError(self.message)

    def get_events(self, namespace: str, since_minutes: int = 60) -> Any:
        raise ClusterError(self.message)

    def get_logs(
        self, namespace: str, pod: str, container: str | None = None, tail_lines: int = 100
    ) -> Any:
        raise ClusterError(self.message)

    def get_deployment(self, namespace: str, name: str) -> Any:
        raise ClusterError(self.message)

    def query_prometheus(self, query: str) -> Any:
        raise ClusterError(self.message)


class UnavailableProvider:
    """Stands in for a provider that could not be built. Same interface, no calls."""

    def __init__(self, name: str, message: str) -> None:
        self.name = name
        self.model = "unavailable"
        self.message = message

    def complete(self, messages: Any, tools: Any = None, response_schema: Any = None) -> Any:
        raise ProviderError(self.message)


def _cluster_from_settings(settings: Any) -> ClusterClient:
    token_path = Path(settings.kube_token_path)
    in_cluster = token_path.exists()
    if in_cluster:
        return InClusterClient(
            api_url=settings.kube_api_url,
            token_path=token_path,
            ca_path=Path(settings.kube_ca_path),
            prometheus_url=settings.prometheus_url,
            timeout_s=settings.diagnose_http_timeout_s,
            max_log_lines=settings.diagnose_max_log_lines,
        )
    if settings.llm_provider == "mock":
        # Mock mode means "no cluster needed": serve the fixtures instead.
        return MockClusterClient(max_log_lines=settings.diagnose_max_log_lines)
    return UnavailableCluster(
        f"no ServiceAccount token at {token_path}: the api is not running in a pod "
        "(or automountServiceAccountToken is false), so there is nothing to diagnose"
    )


def _provider_from_settings(settings: Any) -> Provider:
    try:
        return build_provider(
            provider=settings.llm_provider,
            model=settings.llm_model,
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url,
            timeout_s=settings.llm_timeout_s,
            namespace=settings.diagnose_default_namespace or "agent-dev",
        )
    except ProviderError as exc:
        # Log the reason once, at startup, and keep the api alive.
        log.warning(
            "diagnose_provider_unavailable",
            extra={"fields": {"event": "diagnose_provider_unavailable", "provider": settings.llm_provider, "error": str(exc)}},
        )
        return UnavailableProvider(settings.llm_provider, str(exc))


def build_engine(settings: Any) -> DiagnosisEngine:
    return DiagnosisEngine(
        cluster=_cluster_from_settings(settings),
        provider=_provider_from_settings(settings),
        max_rounds=settings.diagnose_max_rounds,
        max_log_lines=settings.diagnose_max_log_lines,
        allowed_namespaces=settings.diagnose_namespaces,
        timeout_s=settings.diagnose_timeout_s,
        cache_ttl_s=settings.diagnose_cache_ttl_s,
        rate_limit_per_minute=settings.diagnose_rate_limit_per_minute,
        default_namespace=settings.diagnose_default_namespace or "default",
    )
