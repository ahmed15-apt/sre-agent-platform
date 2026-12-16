"""Read-only access to the cluster.

This module is the only place in the service that talks to the Kubernetes API
and to Prometheus. Two properties matter more than the code in it:

1. **There is no way to express a write.** `_get()` is the single request
   method in this file. It always uses HTTP GET. There is no `_post`, no
   `_patch`, no `_delete`, and no generic `request(method, ...)`. A future
   contributor who wants to scale a deployment has to add a new HTTP verb here,
   in a file whose docstring says not to, rather than mistyping a verb inside a
   model-driven code path.
2. **The ServiceAccount behind it has no write verbs either.** The Role in
   agent-gitops/charts/api/templates/rbac.yaml grants get/list/watch on five
   resources and nothing else. So even if this file were wrong, the API server
   would refuse the request. The two layers are independent on purpose.

What the agent can read is also deliberately narrow: pods, pod logs, events,
deployments and replicasets, and services. It cannot read Secrets, ConfigMaps,
ServiceAccounts or RBAC objects, which means a prompt-injected model cannot be
talked into exfiltrating a credential through a tool call.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

import httpx

DNS_LABEL = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")
SA_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")


class ClusterError(RuntimeError):
    """A read failed. Carries a message a human can act on, never a stack trace."""


class ClusterUnavailable(ClusterError):
    """No usable credentials or no reachable API server."""


def validate_namespace(namespace: str) -> str:
    """Reject anything that is not a DNS-1123 label.

    The value is interpolated into a URL path, so this is also what stops a
    model from asking for `../../secrets` and reaching a different endpoint.
    """
    if not namespace or not DNS_LABEL.match(namespace) or len(namespace) > 63:
        raise ClusterError(f"invalid namespace name: {namespace!r}")
    return namespace


def validate_name(name: str) -> str:
    if not name or not DNS_LABEL.match(name) or len(name) > 253:
        raise ClusterError(f"invalid resource name: {name!r}")
    return name


def _age(created: str | None) -> str:
    if not created:
        return "?"
    try:
        started = datetime.fromisoformat(created.replace("Z", "+00:00"))
    except ValueError:
        return "?"
    seconds = max(0, int((datetime.now(timezone.utc) - started).total_seconds()))
    if seconds < 120:
        return f"{seconds}s"
    if seconds < 7200:
        return f"{seconds // 60}m"
    if seconds < 172800:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


class ClusterClient(Protocol):
    """The six reads the agent is allowed to make. Nothing else exists.

    Tests implement this protocol with a fake; mock mode implements it over
    app/diagnose/fixtures.py. Keeping it this small is the point.
    """

    def list_pods(self, namespace: str) -> list[dict[str, Any]]: ...

    def get_pod(self, namespace: str, name: str) -> dict[str, Any]: ...

    def get_events(self, namespace: str, since_minutes: int = 60) -> list[dict[str, Any]]: ...

    def get_logs(
        self, namespace: str, pod: str, container: str | None = None, tail_lines: int = 100
    ) -> str: ...

    def get_deployment(self, namespace: str, name: str) -> dict[str, Any]: ...

    def query_prometheus(self, query: str) -> list[dict[str, Any]]: ...


class InClusterClient:
    """Talks to the API server with the pod's ServiceAccount token.

    One client per diagnosis request: the token is read once, the connection
    pool is short-lived, and nothing is shared between requests.
    """

    def __init__(
        self,
        api_url: str = "https://kubernetes.default.svc",
        token_path: Path = SA_DIR / "token",
        ca_path: Path = SA_DIR / "ca.crt",
        prometheus_url: str = "",
        timeout_s: float = 10.0,
        max_log_lines: int = 200,
    ) -> None:
        self.api_url = api_url.rstrip("/")
        self.prometheus_url = prometheus_url.rstrip("/")
        self.timeout_s = timeout_s
        self.max_log_lines = max_log_lines
        try:
            token = Path(token_path).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise ClusterUnavailable(
                "no ServiceAccount token at "
                f"{token_path}: this process is not running in a pod, "
                "or automountServiceAccountToken is false"
            ) from exc
        if not token:
            raise ClusterUnavailable(f"empty ServiceAccount token at {token_path}")
        # Never disable verification: an unverified connection to the API server
        # is a man-in-the-middle waiting to happen.
        verify: Any = str(ca_path) if Path(ca_path).exists() else True
        self._client = httpx.Client(
            base_url=self.api_url,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=timeout_s,
            verify=verify,
        )

    # -- the only request path in the service --------------------------------
    # Three helpers, one HTTP verb. There is no method here that can send a
    # POST, PATCH, PUT or DELETE, which is the point.
    def _request(self, path: str, params: dict[str, Any] | None = None) -> httpx.Response:
        """Issue one GET and turn every failure into a message a human can act on."""
        try:
            resp = self._client.get(path, params=params)
        except httpx.HTTPError as exc:
            raise ClusterError(f"cannot reach the Kubernetes API: {type(exc).__name__}") from exc
        if resp.status_code == 403:
            raise ClusterError(
                "the API server refused this read (403): the ServiceAccount is not "
                "allowed to read that resource. That is the RBAC working as designed."
            )
        if resp.status_code == 404:
            raise ClusterError(f"not found: {path}")
        if resp.status_code >= 400:
            raise ClusterError(f"API server returned {resp.status_code} for {path}")
        return resp

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        resp = self._request(path, params)
        try:
            return resp.json()
        except ValueError as exc:
            raise ClusterError(f"API server returned non-JSON for {path}") from exc

    def _get_text(self, path: str, params: dict[str, Any] | None = None) -> str:
        """For pods/log, which answers with plain text, not JSON."""
        return self._request(path, params).text

    # -- reads ---------------------------------------------------------------
    def list_pods(self, namespace: str) -> list[dict[str, Any]]:
        body = self._get(f"/api/v1/namespaces/{validate_namespace(namespace)}/pods")
        pods = []
        for item in body.get("items", [])[:200]:
            status = item.get("status", {})
            statuses = status.get("containerStatuses") or []
            ready = sum(1 for c in statuses if c.get("ready"))
            pods.append(
                {
                    "name": item["metadata"]["name"],
                    "phase": status.get("phase"),
                    "ready": f"{ready}/{len(item.get('spec', {}).get('containers', []))}",
                    "restarts": sum(int(c.get("restartCount", 0)) for c in statuses),
                    "node": item.get("spec", {}).get("nodeName"),
                    "age": _age(item["metadata"].get("creationTimestamp")),
                    "containers": [
                        {
                            "name": c.get("name"),
                            "ready": bool(c.get("ready")),
                            "restarts": int(c.get("restartCount", 0)),
                            "last_state": (c.get("lastState") or {}).get("terminated", {}).get("reason"),
                        }
                        for c in statuses
                    ],
                }
            )
        return pods

    def get_pod(self, namespace: str, name: str) -> dict[str, Any]:
        item = self._get(f"/api/v1/namespaces/{validate_namespace(namespace)}/pods/{validate_name(name)}")
        status = item.get("status", {})
        owner = "none"
        for ref in item["metadata"].get("ownerReferences") or []:
            owner = f"{ref.get('kind')}/{ref.get('name')}"
        containers = []
        for c in status.get("containerStatuses") or []:
            containers.append(
                {
                    "name": c.get("name"),
                    "image": c.get("image"),
                    "ready": bool(c.get("ready")),
                    "restarts": int(c.get("restartCount", 0)),
                    "state": c.get("state"),
                    "last_state": c.get("lastState"),
                }
            )
        return {
            "name": item["metadata"]["name"],
            "namespace": namespace,
            "phase": status.get("phase"),
            "owner": owner,
            "node": item.get("spec", {}).get("nodeName"),
            "conditions": [
                {"type": c.get("type"), "status": c.get("status"), "reason": c.get("reason")}
                for c in status.get("conditions") or []
            ],
            "containers": containers,
        }

    def get_events(self, namespace: str, since_minutes: int = 60) -> list[dict[str, Any]]:
        body = self._get(f"/api/v1/namespaces/{validate_namespace(namespace)}/events")
        cutoff = time.time() - max(1, since_minutes) * 60
        events = []
        for item in body.get("items", []):
            stamp = item.get("lastTimestamp") or item.get("eventTime") or item.get("metadata", {}).get("creationTimestamp")
            try:
                when = datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
            except (TypeError, ValueError):
                when = 0.0
            if when < cutoff:
                continue
            involved = item.get("involvedObject", {})
            events.append(
                {
                    "type": item.get("type"),
                    "reason": item.get("reason"),
                    "object": f"{involved.get('kind')}/{involved.get('name')}",
                    "message": item.get("message"),
                    "count": item.get("count"),
                    "last_seen": stamp,
                }
            )
        # Warnings first, then newest: the model reads the top of the list. Two
        # stable passes, because "newest first" and "warnings first" conflict in
        # one key and the sort is cheap at this size.
        events.sort(key=lambda e: str(e["last_seen"]), reverse=True)
        events.sort(key=lambda e: e["type"] != "Warning")
        return events[:100]

    def get_logs(
        self, namespace: str, pod: str, container: str | None = None, tail_lines: int = 100
    ) -> str:
        limit = max(1, min(int(tail_lines), self.max_log_lines))
        params: dict[str, Any] = {"tailLines": limit}
        if container:
            params["container"] = validate_name(container)
        text = self._get_text(
            f"/api/v1/namespaces/{validate_namespace(namespace)}/pods/{validate_name(pod)}/log",
            params=params,
        )
        # The API honours tailLines, but a container that writes without newlines
        # can still return one enormous line. Cap the bytes as well as the lines.
        lines = str(text).splitlines()[-limit:]
        return "\n".join(lines)[:20000]

    def get_deployment(self, namespace: str, name: str) -> dict[str, Any]:
        item = self._get(
            f"/apis/apps/v1/namespaces/{validate_namespace(namespace)}/deployments/{validate_name(name)}"
        )
        status = item.get("status", {})
        spec = item.get("spec", {})
        containers = (spec.get("template", {}).get("spec", {}) or {}).get("containers") or []
        return {
            "name": item["metadata"]["name"],
            "namespace": namespace,
            "replicas": {
                "desired": spec.get("replicas", 0),
                "ready": status.get("readyReplicas", 0),
                "available": status.get("availableReplicas", 0),
                "updated": status.get("updatedReplicas", 0),
            },
            "images": [c.get("image") for c in containers],
            "conditions": [
                {"type": c.get("type"), "status": c.get("status"), "reason": c.get("reason")}
                for c in status.get("conditions") or []
            ],
            "resources": [
                {"name": c.get("name"), "resources": c.get("resources")} for c in containers
            ],
        }

    def query_prometheus(self, query: str) -> list[dict[str, Any]]:
        if not self.prometheus_url:
            raise ClusterError("PROMETHEUS_URL is not configured; the metric tool is unavailable")
        if not query or len(query) > 1000:
            raise ClusterError("query must be a non-empty PromQL expression under 1000 characters")
        try:
            resp = httpx.get(
                f"{self.prometheus_url}/api/v1/query",
                params={"query": query},
                timeout=self.timeout_s,
            )
        except httpx.HTTPError as exc:
            raise ClusterError(f"cannot reach Prometheus: {type(exc).__name__}") from exc
        if resp.status_code >= 400:
            raise ClusterError(f"Prometheus returned {resp.status_code} for the query")
        try:
            body = resp.json()
        except ValueError as exc:
            raise ClusterError("Prometheus returned non-JSON") from exc
        if body.get("status") != "success":
            raise ClusterError(f"Prometheus error: {str(body.get('error'))[:200]}")
        results = []
        for series in (body.get("data", {}).get("result") or [])[:20]:
            results.append({"metric": series.get("metric", {}), "value": series.get("value", [None, None])[1]})
        return results


class MockClusterClient:
    """Serves app/diagnose/fixtures.py. Same protocol, no network, no token."""

    def __init__(self, namespace: str = "agent-dev", max_log_lines: int = 200) -> None:
        from . import fixtures

        self.namespace = namespace
        self.max_log_lines = max_log_lines
        self._fixtures = fixtures

    def list_pods(self, namespace: str) -> list[dict[str, Any]]:
        validate_namespace(namespace)
        return list(self._fixtures.PODS.get(namespace, []))

    def get_pod(self, namespace: str, name: str) -> dict[str, Any]:
        validate_namespace(namespace)
        detail = self._fixtures.POD_DETAIL.get(name)
        if detail is None:
            raise ClusterError(f"not found: pod {namespace}/{name}")
        return detail

    def get_events(self, namespace: str, since_minutes: int = 60) -> list[dict[str, Any]]:
        validate_namespace(namespace)
        return list(self._fixtures.EVENTS.get(namespace, []))

    def get_logs(
        self, namespace: str, pod: str, container: str | None = None, tail_lines: int = 100
    ) -> str:
        validate_namespace(namespace)
        limit = max(1, min(int(tail_lines), self.max_log_lines))
        text = self._fixtures.LOGS.get(pod)
        if text is None:
            raise ClusterError(f"not found: logs for pod {namespace}/{pod}")
        return "\n".join(text.splitlines()[-limit:])

    def get_deployment(self, namespace: str, name: str) -> dict[str, Any]:
        validate_namespace(namespace)
        detail = self._fixtures.DEPLOYMENTS.get(name)
        if detail is None:
            raise ClusterError(f"not found: deployment {namespace}/{name}")
        return detail

    def query_prometheus(self, query: str) -> list[dict[str, Any]]:
        return list(self._fixtures.PROMETHEUS.get(query, self._fixtures.PROMETHEUS["default"]))
