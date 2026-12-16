"""Tests for the diagnosis agent.

No cluster and no API key: the Kubernetes client is a fake that records calls,
and the model is a fake that replays a script. That is enough to test the parts
that actually break - the loop, the round cap, the refusals, the validation -
without mocking the thing under test.
"""

import json

import pytest

from app.diagnose import tools
from app.diagnose.agent import DiagnosisEngine
from app.diagnose.cluster import ClusterError, validate_namespace
from app.diagnose.models import Diagnosis, diagnosis_json_schema
from app.diagnose.providers import LLMResult, ProviderError, ToolCall, build_provider
from app.main import app
from tests.conftest import metric_value

VALID_DIAGNOSIS = {
    "severity": "critical",
    "summary": "worker has no ready replicas",
    "root_cause": "the worker cannot reach Redis on the configured port, so it exits and backs off",
    "evidence": [{"fact": "pod ready 0/1 with 7 restarts", "source": "get_pods namespace=agent-dev"}],
    "suggested_actions": [{"action": "check REDIS_URL", "why": "it names the wrong port"}],
    "confidence": 0.7,
}


class FakeCluster:
    """Records every call. Can fail one method on purpose."""

    def __init__(self, fail_on=()):
        self.calls = []
        self.fail_on = set(fail_on)

    def list_pods(self, namespace):
        self.calls.append(("list_pods", {"namespace": namespace}))
        return [{"name": "worker-1", "phase": "Running", "ready": "0/1", "restarts": 7, "containers": []}]

    def get_events(self, namespace, since_minutes=60):
        self.calls.append(("get_events", {"namespace": namespace, "since_minutes": since_minutes}))
        return [{"type": "Warning", "reason": "BackOff", "object": "Pod/worker-1", "message": "back-off", "count": 7}]

    def get_logs(self, namespace, pod, container=None, tail_lines=100):
        self.calls.append(("get_logs", {"namespace": namespace, "pod": pod, "tail_lines": tail_lines}))
        if "get_logs" in self.fail_on:
            raise ClusterError("container worker is not running: logs unavailable")
        return "ConnectionError: Error 111 connecting to redis:6380"

    def get_pod(self, namespace, name):
        self.calls.append(("get_pod", {"namespace": namespace, "name": name}))
        return {"name": name, "phase": "Running"}

    def get_deployment(self, namespace, name):
        self.calls.append(("get_deployment", {"namespace": namespace, "name": name}))
        return {"name": name, "replicas": {"desired": 1, "ready": 0}}

    def query_prometheus(self, query):
        self.calls.append(("query_prometheus", {"query": query}))
        return [{"metric": {"job": "worker"}, "value": "0"}]

    def tools_called(self):
        return [name for name, _ in self.calls if name not in {"list_pods", "get_events"}]


def final(**overrides):
    body = dict(VALID_DIAGNOSIS)
    body.update(overrides)
    return LLMResult(content=json.dumps(body), prompt_tokens=100, completion_tokens=50)


def ask(tool_name, **arguments):
    return LLMResult(tool_calls=[ToolCall(id=f"call_{tool_name}", name=tool_name, arguments=arguments)])


class FakeModel:
    """Replays a script, then answers with a valid diagnosis.

    A call with `tools=None` is the engine's forced conclusion, so it answers
    with the final JSON rather than another tool request - same as a real model.
    """

    name = "fake"
    model = "fake-1"

    def __init__(self, script=(), fallback=None):
        self.script = list(script)
        self.fallback = fallback
        self.calls = []

    def complete(self, messages, tools=None, response_schema=None):
        self.calls.append({"messages": [dict(m) for m in messages], "tools": tools, "schema": response_schema})
        if tools is None:
            return final()
        if self.script:
            return self.script.pop(0)
        if self.fallback is not None:
            return self.fallback
        return final()


@pytest.fixture()
def make_engine(client):
    """Install a fresh engine on the app for one test, then put the old one back.

    The app builds its own engine at startup (mock provider, fixture cluster), so
    every test gets a clean rate limiter and cache rather than sharing the
    process-wide ones.
    """
    previous = getattr(app.state, "diagnose", None)

    def _make(cluster=None, provider=None, **kwargs):
        kwargs.setdefault("allowed_namespaces", ("agent-dev",))
        kwargs.setdefault("default_namespace", "agent-dev")
        engine = DiagnosisEngine(cluster or FakeCluster(), provider or FakeModel(), **kwargs)
        app.state.diagnose = engine
        return engine

    yield _make
    app.state.diagnose = previous


def test_happy_path_returns_a_structured_diagnosis(client, make_engine):
    model = FakeModel()
    make_engine(provider=model)

    resp = client.post("/diagnose", json={"namespace": "agent-dev"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["diagnosis"]["severity"] == "critical"
    assert 0.0 <= body["diagnosis"]["confidence"] <= 1.0
    assert body["diagnosis"]["evidence"][0]["source"].startswith("get_pods")
    assert body["rounds"] == 1
    assert body["provider"] == "fake"
    assert body["tool_calls"] == []


def test_model_tool_call_is_executed_and_fed_back(client, make_engine):
    cluster = FakeCluster()
    model = FakeModel(script=[ask("get_logs", namespace="agent-dev", pod="worker-1", tail_lines=40)])
    make_engine(cluster=cluster, provider=model)
    before = metric_value(client, "tool_calls_total", tool="get_logs", outcome="ok")

    resp = client.post("/diagnose", json={"namespace": "agent-dev"})

    assert resp.status_code == 200
    assert cluster.tools_called() == ["get_logs"]
    assert resp.json()["tool_calls"][0]["tool"] == "get_logs"
    # The model's second turn must contain the tool result, or the loop is useless.
    second_turn = model.calls[1]["messages"]
    assert any(m["role"] == "tool" and "redis:6380" in m["content"] for m in second_turn)
    assert metric_value(client, "tool_calls_total", tool="get_logs", outcome="ok") == before + 1


def test_a_failing_tool_is_reported_to_the_model_and_the_loop_continues(client, make_engine):
    cluster = FakeCluster(fail_on={"get_logs"})
    model = FakeModel(script=[ask("get_logs", namespace="agent-dev", pod="worker-1")])
    make_engine(cluster=cluster, provider=model)
    before = metric_value(client, "tool_calls_total", tool="get_logs", outcome="error")

    resp = client.post("/diagnose", json={"namespace": "agent-dev"})

    assert resp.status_code == 200
    assert resp.json()["tool_calls"][0]["outcome"] == "error"
    tool_message = next(m for m in model.calls[1]["messages"] if m["role"] == "tool")
    assert "ClusterError" in tool_message["content"]
    assert metric_value(client, "tool_calls_total", tool="get_logs", outcome="error") == before + 1


def test_round_cap_stops_the_loop_and_forces_a_conclusion(client, make_engine):
    model = FakeModel(fallback=ask("list_pods", namespace="agent-dev"))
    make_engine(provider=model, max_rounds=2)

    resp = client.post("/diagnose", json={"namespace": "agent-dev"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["rounds"] == 2
    assert len(body["tool_calls"]) == 2
    assert any("budget" in note for note in body["notes"])
    # Two tool rounds, then one forced conclusion with no tools and the schema on.
    assert len(model.calls) == 3
    assert model.calls[-1]["tools"] is None
    assert model.calls[-1]["schema"] is not None


def test_a_write_tool_name_is_refused_before_it_reaches_the_cluster(client, make_engine):
    cluster = FakeCluster()
    model = FakeModel(script=[ask("delete_pod", namespace="agent-dev", name="worker-1")])
    make_engine(cluster=cluster, provider=model)
    before = metric_value(client, "tool_calls_total", tool="not_allowed", outcome="refused")

    resp = client.post("/diagnose", json={"namespace": "agent-dev"})

    assert resp.status_code == 200
    record = resp.json()["tool_calls"][0]
    assert record["outcome"] == "refused"
    assert "read-only" in record["detail"]
    assert "delete_pod" not in cluster.tools_called()
    assert metric_value(client, "tool_calls_total", tool="not_allowed", outcome="refused") == before + 1


def test_a_namespace_outside_the_allowlist_is_refused(client, make_engine):
    cluster = FakeCluster()
    model = FakeModel(script=[ask("list_pods", namespace="kube-system")])
    make_engine(cluster=cluster, provider=model)

    resp = client.post("/diagnose", json={"namespace": "agent-dev"})

    assert resp.status_code == 200
    assert resp.json()["tool_calls"][0]["outcome"] == "refused"
    assert all(call != ("list_pods", {"namespace": "kube-system"}) for call in cluster.calls)


def test_a_namespace_outside_the_allowlist_is_rejected_on_the_endpoint(client, make_engine):
    make_engine()
    resp = client.post("/diagnose", json={"namespace": "kube-system"})
    assert resp.status_code == 400
    assert "allowlist" in resp.json()["detail"]


def test_log_tail_is_capped_hard(client, make_engine):
    cluster = FakeCluster()
    model = FakeModel(script=[ask("get_logs", namespace="agent-dev", pod="worker-1", tail_lines=100000)])
    make_engine(cluster=cluster, provider=model, max_log_lines=50)

    client.post("/diagnose", json={"namespace": "agent-dev"})

    logs_call = next(c for c in cluster.calls if c[0] == "get_logs")
    assert logs_call[1]["tail_lines"] == 50


def test_rate_limit_returns_429_with_retry_after(client, make_engine):
    make_engine(rate_limit_per_minute=1)

    first = client.post("/diagnose", json={"namespace": "agent-dev"})
    second = client.post("/diagnose", json={"namespace": "agent-dev"})

    assert first.status_code == 200
    assert second.status_code == 429
    assert int(second.headers["retry-after"]) >= 1


def test_a_cache_hit_does_not_call_the_model_again(client, make_engine):
    model = FakeModel()
    make_engine(provider=model, cache_ttl_s=60)

    first = client.post("/diagnose", json={"namespace": "agent-dev", "question": "what is wrong?"})
    second = client.post("/diagnose", json={"namespace": "agent-dev", "question": "what is wrong?"})

    assert first.json()["cached"] is False
    assert second.json()["cached"] is True
    assert len(model.calls) == 1


def test_a_different_question_is_not_served_from_the_cache(client, make_engine):
    model = FakeModel()
    make_engine(provider=model, cache_ttl_s=60)

    client.post("/diagnose", json={"namespace": "agent-dev", "question": "why is the worker down?"})
    client.post("/diagnose", json={"namespace": "agent-dev", "question": "is the api healthy?"})

    assert len(model.calls) == 2


def test_diagnose_health_needs_no_model_at_all(client, make_engine):
    class ExplodingModel:
        name = "exploding"
        model = "none"

        def complete(self, *args, **kwargs):
            raise AssertionError("the health scan must not call the model")

    make_engine(cluster=FakeCluster(), provider=ExplodingModel())

    resp = client.get("/diagnose/health", params={"namespace": "agent-dev"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["healthy"] is False
    assert {f["kind"] for f in body["findings"]} >= {"not_ready", "event:BackOff"}


def test_prose_instead_of_json_is_a_502(client, make_engine):
    class ProseModel(FakeModel):
        def complete(self, messages, tools=None, response_schema=None):
            self.calls.append({"messages": messages, "tools": tools, "schema": response_schema})
            return LLMResult(content="The worker looks unhealthy. Try restarting it.")

    make_engine(provider=ProseModel())

    resp = client.post("/diagnose", json={"namespace": "agent-dev"})

    assert resp.status_code == 502
    assert "schema" in resp.json()["detail"]


def test_confidence_out_of_range_is_rejected(client, make_engine):
    class BadNumberModel(FakeModel):
        def complete(self, messages, tools=None, response_schema=None):
            self.calls.append({"messages": messages, "tools": tools, "schema": response_schema})
            return final(confidence=1.9)

    make_engine(provider=BadNumberModel())

    resp = client.post("/diagnose", json={"namespace": "agent-dev"})

    assert resp.status_code == 502


def test_the_json_schema_is_strict_everywhere():
    schema = diagnosis_json_schema()

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "object" and "properties" in node:
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(schema)
    assert set(schema["required"]) == set(schema["properties"])
    Diagnosis.model_validate(VALID_DIAGNOSIS)


def test_provider_selection_is_explicit():
    assert build_provider("mock").name == "mock"

    gemini = build_provider("gemini", api_key="test-key")
    assert gemini.base_url.endswith("generativelanguage.googleapis.com/v1beta/openai")
    assert gemini.model

    nvidia = build_provider("nvidia", api_key="test-key", model="some/model")
    assert nvidia.base_url.endswith("integrate.api.nvidia.com/v1")
    assert nvidia.model == "some/model"

    with pytest.raises(ProviderError):
        build_provider("openai")
    with pytest.raises(ProviderError):
        build_provider("gemini", api_key="")


def test_the_tool_allowlist_is_closed():
    assert tools.TOOL_ALLOWLIST == {
        "list_pods",
        "get_pod",
        "get_events",
        "get_logs",
        "get_deployment",
        "query_prometheus",
    }
    for name in ("delete_pod", "scale_deployment", "exec_into_pod", "create_namespace"):
        with pytest.raises(tools.ToolRefused):
            tools.check_allowed(name)


def test_a_namespace_cannot_escape_the_url_path():
    for bad in ("../../secrets", "kube-system/../x", "", "UPPER"):
        with pytest.raises(ClusterError):
            validate_namespace(bad)


# --- the live client, without a cluster -------------------------------------
# httpx.MockTransport lets the real InClusterClient code run - URL building, the
# text-versus-JSON split, the error mapping - against a scripted HTTP handler.
# It is the closest thing to a cluster that can run in CI.


def _in_cluster(tmp_path, handler):
    import httpx

    from app.diagnose.cluster import InClusterClient

    token = tmp_path / "token"
    token.write_text("a-service-account-token", encoding="utf-8")
    client = InClusterClient(
        api_url="https://kube.test",
        token_path=token,
        ca_path=tmp_path / "absent-ca.crt",
        prometheus_url="http://prom.test",
        max_log_lines=50,
    )
    client._client = httpx.Client(base_url="https://kube.test", transport=httpx.MockTransport(handler))
    return client


def test_the_live_client_only_ever_sends_get(tmp_path):
    methods = []

    def handler(request):
        import httpx

        methods.append(request.method)
        if request.url.path.endswith("/log"):
            return httpx.Response(200, text="a log line\n")
        if request.url.path.endswith("/pods"):
            return httpx.Response(200, json={"items": []})
        if request.url.path.endswith("/events"):
            return httpx.Response(200, json={"items": []})
        if "/deployments/" in request.url.path:
            return httpx.Response(200, json={"metadata": {"name": "worker"}, "spec": {}, "status": {}})
        return httpx.Response(200, json={"metadata": {"name": "worker-1"}, "spec": {}, "status": {}})

    client = _in_cluster(tmp_path, handler)
    client.list_pods("agent-dev")
    client.get_events("agent-dev")
    client.get_pod("agent-dev", "worker-1")
    client.get_deployment("agent-dev", "worker")
    client.get_logs("agent-dev", "worker-1")

    assert methods == ["GET"] * 5


def test_the_live_client_reads_logs_as_text_and_caps_the_tail(tmp_path):
    seen = {}

    def handler(request):
        import httpx

        seen.update(dict(request.url.params))
        return httpx.Response(200, text="line one\nline two\nline three\n")

    client = _in_cluster(tmp_path, handler)
    text = client.get_logs("agent-dev", "worker-1", container="worker", tail_lines=100000)

    assert text == "line one\nline two\nline three"
    assert seen["tailLines"] == "50"  # the client's own cap, not the caller's number


def test_the_live_client_turns_a_403_into_the_read_only_message(tmp_path):
    def handler(request):
        import httpx

        return httpx.Response(403, json={"kind": "Status", "code": 403})

    client = _in_cluster(tmp_path, handler)
    with pytest.raises(ClusterError) as excinfo:
        client.list_pods("agent-dev")
    assert "RBAC working as designed" in str(excinfo.value)


def test_a_pod_without_a_token_is_unavailable_not_a_crash(tmp_path):
    from app.diagnose.cluster import ClusterUnavailable, InClusterClient

    with pytest.raises(ClusterUnavailable):
        InClusterClient(token_path=tmp_path / "no-such-token")


def test_the_prometheus_query_is_a_get_with_a_timeout(tmp_path, monkeypatch):
    import httpx

    calls = []

    def fake_get(url, params=None, timeout=None):
        calls.append({"url": url, "params": params, "timeout": timeout})
        return httpx.Response(200, json={"status": "success", "data": {"result": [{"metric": {"job": "worker"}, "value": [0, "0"]}]}})

    monkeypatch.setattr("app.diagnose.cluster.httpx.get", fake_get)
    client = _in_cluster(tmp_path, lambda request: httpx.Response(200, json={}))

    result = client.query_prometheus('up{namespace="agent-dev"}')

    assert result == [{"metric": {"job": "worker"}, "value": "0"}]
    assert calls[0]["url"] == "http://prom.test/api/v1/query"
    assert calls[0]["timeout"] is not None
