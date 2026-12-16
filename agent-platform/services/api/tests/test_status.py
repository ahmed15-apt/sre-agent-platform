"""Tests for GET /status.

The assembly is what breaks here, not the HTTP: a missing source turning into a
zero, a cached payload that never expires, an error rate divided by a zero rate.
The Prometheus call itself is tested against httpx.MockTransport, and the rest of
the tests script the sources so each branch of the status rule is reachable.
"""

import dataclasses
import time
import types

import httpx
import pytest

from app.config import get_settings
from app.main import app
from app.status import StatusCollector


class FakeRedis:
    def __init__(self, pong=True, heartbeat=None, raises=False):
        self.pong = pong
        self.heartbeat = heartbeat
        self.raises = raises

    async def ping(self):
        if self.raises:
            raise ConnectionError("connection refused")
        return self.pong

    async def get(self, key):
        if self.raises:
            raise ConnectionError("connection refused")
        return self.heartbeat


def dependency(redis=None):
    return types.SimpleNamespace(redis=redis)


def settings(**over):
    """Real settings, with a Prometheus URL so the query branch is reachable.

    Without it every test would take the "not configured" path, which is a
    different test (see test_the_endpoint_returns_200_even_when_every_source_is_broken).
    """
    base = get_settings()
    base = dataclasses.replace(base, prometheus_url="http://prom.test")
    return dataclasses.replace(base, **over)


def collector_with(values, dependency_state=None, **settings_over):
    """A collector whose Prometheus answers are scripted.

    `values` maps a query to the scalar it returns; anything absent returns None,
    which is exactly what a real unreachable Prometheus produces.
    """
    calls = []

    async def fake_scalar(self, client, query):
        calls.append(query)
        return values.get(query)

    collector = StatusCollector(
        settings(**settings_over),
        dependency=dependency_state or dependency(FakeRedis(heartbeat=str(int(time.time())))),
    )
    collector._prometheus_scalar = types.MethodType(fake_scalar, collector)
    collector.calls = calls
    return collector, calls


def healthy_values():
    return {
        status_module_query("request_rate"): 4.5,
        status_module_query("error_rate"): 0.009,
        status_module_query("p95"): 0.12,
        status_module_query("availability"): 0.9992,
        status_module_query("web_up"): 1.0,
        status_module_query("worker_up"): 1.0,
    }


def status_module_query(name):
    from app import status as module

    return {
        "request_rate": module.QUERY_REQUEST_RATE,
        "error_rate": module.QUERY_ERROR_RATE,
        "p95": module.QUERY_P95,
        "availability": module.QUERY_AVAILABILITY,
        "web_up": module.QUERY_WEB_UP,
        "worker_up": module.QUERY_WORKER_UP,
    }[name]


def run(collector):
    import asyncio

    return asyncio.run(collector.get())


def test_everything_healthy_is_operational_with_real_numbers():
    collector, _ = collector_with(healthy_values())

    payload = run(collector)

    assert payload.status == "operational"
    assert [s.name for s in payload.services] == ["web", "api", "redis", "worker"]
    assert all(s.state == "up" for s in payload.services)
    assert payload.traffic.request_rate_per_second == 4.5
    assert payload.traffic.error_rate == pytest.approx(0.002, abs=1e-6)
    assert payload.traffic.p95_latency_ms == 120.0
    assert payload.slo.availability == pytest.approx(0.9992)
    # 0.08% consumed of a 0.5% budget leaves 84%.
    assert payload.slo.error_budget_remaining == pytest.approx(0.84, abs=1e-3)


def test_the_payload_is_cached_so_a_5_second_refresh_is_cheap():
    collector, calls = collector_with(healthy_values(), status_cache_seconds=2.0)

    run(collector)
    first = len(calls)
    run(collector)
    run(collector)

    assert first == 6  # six queries, once
    assert len(calls) == first


def test_the_cache_expires():
    collector, calls = collector_with(healthy_values(), status_cache_seconds=0.01)
    run(collector)
    time.sleep(0.02)
    run(collector)
    assert len(calls) == 12


def test_a_missing_prometheus_is_unknown_never_zero():
    collector, _ = collector_with({})

    payload = run(collector)

    assert payload.sources["prometheus"] == "unavailable"
    assert payload.traffic.request_rate_per_second is None
    assert payload.traffic.error_rate is None
    assert payload.traffic.p95_latency_ms is None
    assert payload.slo.availability is None
    assert payload.slo.error_budget_remaining is None
    # No metrics source means the page cannot claim health, but nothing is down.
    assert next(s for s in payload.services if s.name == "web").state == "unknown"
    assert payload.status == "degraded"


def test_redis_down_is_degraded_and_the_heartbeat_is_unknown():
    values = healthy_values()
    del values[status_module_query("worker_up")]  # no scrape to fall back on either
    collector, _ = collector_with(values, dependency_state=dependency(FakeRedis(raises=True)))

    payload = run(collector)

    states = {s.name: s.state for s in payload.services}
    assert states["redis"] == "down"
    assert states["worker"] == "unknown"
    assert payload.status == "degraded"


def test_a_prometheus_scrape_upgrades_an_unknown_worker():
    # Redis is down, so no heartbeat can be read; the scrape still says the
    # worker's metrics endpoint answers, which is better evidence than nothing.
    collector, _ = collector_with(healthy_values(), dependency_state=dependency(FakeRedis(raises=True)))

    payload = run(collector)

    worker = next(s for s in payload.services if s.name == "worker")
    assert worker.state == "up"
    assert payload.sources["worker"] == "prometheus"
    assert payload.status == "degraded"  # redis is still down


def test_a_stale_heartbeat_is_a_degraded_worker():
    old = str(int(time.time()) - 45)
    collector, _ = collector_with(
        {status_module_query("web_up"): 1.0, status_module_query("worker_up"): 1.0},
        dependency_state=dependency(FakeRedis(heartbeat=old)),
    )

    payload = run(collector)

    worker = next(s for s in payload.services if s.name == "worker")
    assert worker.state == "degraded"
    assert "45s" in worker.detail
    assert payload.status == "degraded"


def test_a_worker_with_no_heartbeat_is_down():
    collector, _ = collector_with(
        {status_module_query("web_up"): 1.0},
        dependency_state=dependency(FakeRedis(heartbeat=None)),
    )

    payload = run(collector)

    assert next(s for s in payload.services if s.name == "worker").state == "down"
    assert payload.status == "degraded"


def test_a_high_error_rate_degrades_an_otherwise_healthy_platform():
    values = healthy_values()
    values[status_module_query("error_rate")] = 0.45  # 10% of 4.5/s
    collector, _ = collector_with(values)

    payload = run(collector)

    assert payload.traffic.error_rate == pytest.approx(0.1, abs=1e-6)
    assert payload.status == "degraded"


def test_no_five_hundreds_means_zero_errors_not_unknown():
    # Prometheus returns an empty result for a sum over a label value that has
    # never occurred, so the query comes back None while traffic is flowing.
    values = healthy_values()
    del values[status_module_query("error_rate")]
    collector, _ = collector_with(values)

    payload = run(collector)

    assert payload.traffic.error_rate == 0.0
    assert payload.status == "operational"


def test_no_traffic_reports_no_error_rate_rather_than_zero():
    values = healthy_values()
    values[status_module_query("request_rate")] = 0.0
    values[status_module_query("error_rate")] = 0.0
    collector, _ = collector_with(values)

    payload = run(collector)

    assert payload.traffic.request_rate_per_second == 0.0
    assert payload.traffic.error_rate is None


def test_the_web_tier_being_down_takes_the_status_to_down():
    values = healthy_values()
    values[status_module_query("web_up")] = 0.0
    collector, _ = collector_with(values)

    assert run(collector).status == "down"


def test_prometheus_scalar_parses_a_vector_and_fails_soft():
    import asyncio

    def handler(request):
        if "bad" in str(request.url):
            return httpx.Response(500, text="nope")
        return httpx.Response(200, json={"status": "success", "data": {"result": [{"value": [0, "0.25"]}]}})

    collector = StatusCollector(settings(), dependency=dependency(FakeRedis()))
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    assert asyncio.run(collector._prometheus_scalar(client, "up")) == 0.25
    assert asyncio.run(collector._prometheus_scalar(client, "bad")) is None


def test_prometheus_returning_nan_is_none():
    import asyncio

    def handler(request):
        return httpx.Response(200, json={"status": "success", "data": {"result": [{"value": [0, "NaN"]}]}})

    collector = StatusCollector(settings(), dependency=dependency(FakeRedis()))
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    assert asyncio.run(collector._prometheus_scalar(client, "up")) is None


# --- a diagnosis must not contradict the pill or the topology ---------------


def diagnosis(**over):
    entry = {
        "severity": "critical",
        "summary": "worker has no ready replicas",
        "at": "2026-12-16T08:00:00+00:00",
        "namespace": "agent-dev",
        "sample": False,
        "affected": ["worker"],
    }
    entry.update(over)
    return entry


def collector_with_diagnoses(entries, values=None, **settings_over):
    collector, _ = collector_with(values or healthy_values(), **settings_over)
    collector.recent_diagnoses = lambda limit: entries[:limit]
    return collector


def test_a_mock_diagnosis_is_marked_as_a_sample():
    collector = collector_with_diagnoses([diagnosis(sample=True)])

    payload = run(collector)

    assert payload.diagnoses[0].sample is True


def test_a_mock_diagnosis_never_repaints_a_healthy_platform():
    # The whole point: mock mode is fixture output, so it must not turn a healthy
    # page into a fake incident.
    collector = collector_with_diagnoses([diagnosis(sample=True, affected=["worker", "redis"])])

    payload = run(collector)

    states = {s.name: s.state for s in payload.services}
    assert states["worker"] == "up"
    assert states["redis"] == "up"
    assert payload.status == "operational"


def test_a_real_critical_diagnosis_takes_the_node_down_and_the_pill_with_it():
    collector = collector_with_diagnoses([diagnosis()])

    payload = run(collector)

    worker = next(s for s in payload.services if s.name == "worker")
    assert worker.state == "down"
    assert worker.detail.startswith("diagnosis:")
    assert payload.status == "degraded"


def test_a_real_warning_diagnosis_marks_the_node_degraded():
    collector = collector_with_diagnoses([diagnosis(severity="warning", affected=["redis"])])

    payload = run(collector)

    assert next(s for s in payload.services if s.name == "redis").state == "degraded"
    assert payload.status == "degraded"


def test_a_real_diagnosis_about_nothing_named_still_degrades_the_status():
    collector = collector_with_diagnoses([diagnosis(affected=[])])

    payload = run(collector)

    assert all(s.state == "up" for s in payload.services)
    assert payload.status == "degraded"


def test_an_info_diagnosis_changes_nothing():
    collector = collector_with_diagnoses([diagnosis(severity="info", affected=[])])

    payload = run(collector)

    assert payload.status == "operational"


# --- the endpoint -----------------------------------------------------------


@pytest.fixture()
def status_endpoint(client):
    """Install a collector on the app for one test, then restore it."""
    previous = getattr(app.state, "status", None)

    def _install(collector):
        app.state.status = collector
        return collector

    yield _install
    app.state.status = previous


def test_the_endpoint_returns_200_even_when_every_source_is_broken(client, status_endpoint):
    collector = StatusCollector(
        settings(prometheus_url=""),
        dependency=dependency(None),
    )
    status_endpoint(collector)

    resp = client.get("/status")

    assert resp.status_code == 200
    body = resp.json()
    assert body["sources"]["prometheus"] == "not configured"
    assert {s["state"] for s in body["services"]} == {"unknown", "up"}
    assert resp.headers["cache-control"] == "no-store"


def test_recent_diagnoses_appear_on_the_status_page(client, status_endpoint):
    from app.diagnose.agent import DiagnosisEngine
    from app.diagnose.cluster import MockClusterClient
    from app.diagnose.providers import MockProvider

    engine = DiagnosisEngine(
        MockClusterClient(),
        MockProvider(),
        allowed_namespaces=("agent-dev",),
        default_namespace="agent-dev",
    )
    engine.run(None, "why is the worker down?")
    status_endpoint(
        StatusCollector(
            settings(prometheus_url=""),
            dependency=dependency(FakeRedis(heartbeat=str(int(time.time())))),
            recent_diagnoses=engine.recent_diagnoses,
        )
    )

    body = client.get("/status").json()

    assert len(body["diagnoses"]) == 1
    assert body["diagnoses"][0]["severity"] == "critical"
    assert body["diagnoses"][0]["namespace"] == "agent-dev"
    assert body["diagnoses"][0]["summary"]
    # Mock output is fixture data and says so, so the page can label it.
    assert body["diagnoses"][0]["sample"] is True
    assert body["diagnoses"][0]["affected"] == ["worker", "redis"]
