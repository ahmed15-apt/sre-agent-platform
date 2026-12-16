import json
import logging

from app.logging_setup import JsonFormatter, request_id_var
from app.main import app
from tests.conftest import metric_value


def test_root_returns_identity(client):
    body = client.get("/").json()
    assert body["service"] == "agent-service"
    assert body["metrics"] == "/metrics"


def test_healthz_is_cheap_and_always_ok(client):
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_readyz_ok(client):
    app.state.dependency.healthy = True
    resp = client.get("/readyz")
    assert resp.status_code == 200
    assert resp.json()["checks"][0]["ok"] is True


def test_readyz_fails_when_dependency_down(client):
    app.state.dependency.healthy = False
    resp = client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json()["status"] == "degraded"
    app.state.dependency.healthy = True


def test_work_success_increments_business_metric(client):
    before = metric_value(client, "agent_work_requests_total", outcome="success")
    resp = client.get("/work", params={"latency_ms": 1, "error_rate": 0, "units": 3})
    assert resp.status_code == 200
    assert resp.json()["outcome"] == "success"
    assert metric_value(client, "agent_work_requests_total", outcome="success") == before + 1


def test_work_failure_returns_500_and_counts_as_error(client):
    before = metric_value(client, "agent_work_requests_total", outcome="error")
    resp = client.get("/work", params={"latency_ms": 1, "fail": "true"})
    assert resp.status_code == 500
    assert resp.json()["detail"]["error"] == "simulated_work_failure"
    assert metric_value(client, "agent_work_requests_total", outcome="error") == before + 1


def test_request_counter_uses_route_template_not_raw_path(client):
    client.get("/work", params={"latency_ms": 1, "error_rate": 0})
    text = client.get("/metrics").text
    assert 'route="/work"' in text
    # The raw path with query string must never become a label value.
    assert 'route="/work?' not in text


def test_metrics_endpoint_exposes_expected_series(client):
    client.get("/healthz")
    text = client.get("/metrics").text
    for series in (
        "http_requests_total",
        "http_request_duration_seconds_bucket",
        "http_requests_in_flight",
        "agent_work_requests_total",
        "agent_build_info",
    ):
        assert series in text


def test_metrics_endpoint_is_not_instrumented(client):
    before = metric_value(client, "http_requests_total", route="/metrics")
    client.get("/metrics")
    assert metric_value(client, "http_requests_total", route="/metrics") == before


def test_request_id_is_echoed_and_honoured(client):
    resp = client.get("/healthz", headers={"x-request-id": "abc123"})
    assert resp.headers["x-request-id"] == "abc123"


def test_unmatched_route_is_labelled(client):
    assert client.get("/nope").status_code == 404
    assert 'route="unmatched"' in client.get("/metrics").text


def test_admin_toggle_requires_admin_enabled(client):
    assert client.post("/_admin/dependency", params={"healthy": "false"}).status_code == 200
    assert client.get("/readyz").status_code == 503
    client.post("/_admin/dependency", params={"healthy": "true"})
    assert client.get("/readyz").status_code == 200


def test_json_formatter_emits_one_object_per_line():
    record = logging.LogRecord(
        name="agent.test", level=logging.INFO, pathname=__file__, lineno=1,
        msg="something_happened", args=(), exc_info=None,
    )
    record.fields = {"event": "something_happened", "route": "/work"}
    token = request_id_var.set("rid-1")
    try:
        line = JsonFormatter().format(record)
    finally:
        request_id_var.reset(token)
    payload = json.loads(line)
    assert payload["level"] == "info"
    assert payload["event"] == "something_happened"
    assert payload["request_id"] == "rid-1"
    assert payload["ts"].endswith("Z")
    assert "\n" not in line


def test_openapi_schema_is_valid(client):
    assert client.get("/openapi.json").status_code == 200


class FakeRedis:
    """The smallest possible Redis: enough to prove the wiring, not a mock library."""

    def __init__(self):
        self.lists: dict[str, list[str]] = {}
        self.pings = 0

    async def ping(self):
        self.pings += 1
        return True

    async def lpush(self, key, value):
        self.lists.setdefault(key, []).insert(0, value)
        return len(self.lists[key])

    async def aclose(self):
        return None


def test_readyz_checks_redis_when_configured(client):
    app.state.dependency.redis = FakeRedis()
    try:
        body = client.get("/readyz").json()
        names = [c["name"] for c in body["checks"]]
        assert "redis" in names
        assert body["status"] == "ok"
    finally:
        app.state.dependency.redis = None


def test_readyz_fails_when_redis_is_down(client):
    class Broken(FakeRedis):
        async def ping(self):
            raise ConnectionError("redis is down")

    app.state.dependency.redis = Broken()
    try:
        assert client.get("/readyz").status_code == 503
    finally:
        app.state.dependency.redis = None


def test_work_enqueues_a_job(client):
    fake = FakeRedis()
    app.state.dependency.redis = fake
    try:
        body = client.get("/work", params={"latency_ms": 1, "error_rate": 0}).json()
        assert body["queued"] is True
        assert fake.lists["jobs"] == [body["work_id"]]
    finally:
        app.state.dependency.redis = None
