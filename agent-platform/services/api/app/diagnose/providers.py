"""Model providers: one interface, three implementations.

`mock` needs no key and no network, which is the default so the project runs end
to end on a fresh clone. `gemini` and `nvidia` share one OpenAI-compatible
client: both expose `/chat/completions` with tools and structured output, so the
only differences are the base URL, the model name and the key. That is why there
is no vendor SDK in requirements.txt - one code path, three providers, and no
lock-in to a library that changes shape every quarter.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"

# Model names change; these are defaults you are expected to override with
# LLM_MODEL. Check the provider's catalogue before you file a bug about a 404.
DEFAULT_MODELS = {
    "gemini": "gemini-2.5-flash",
    "nvidia": "meta/llama-3.3-70b-instruct",
}


class ProviderError(RuntimeError):
    """The provider could not be reached, refused the key, or answered badly."""


@dataclass
class ToolCall:
    """One function call requested by the model."""

    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class LLMResult:
    """One turn of the conversation, normalised across providers."""

    content: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0


class Provider(Protocol):
    name: str
    model: str

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        response_schema: dict[str, Any] | None = None,
    ) -> LLMResult: ...


class OpenAICompatProvider:
    """Gemini and NVIDIA, through the same OpenAI-shaped endpoint."""

    def __init__(
        self,
        name: str,
        base_url: str,
        model: str,
        api_key: str,
        timeout_s: float = 30.0,
        max_tokens: int = 1200,
    ) -> None:
        if not api_key:
            raise ProviderError(
                f"provider {name!r} needs an API key. Set LLM_API_KEY, or run with "
                "LLM_PROVIDER=mock, which needs nothing."
            )
        self.name = name
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        self.max_tokens = max_tokens
        # Held in a private attribute and never logged, never put in a response,
        # never included in an error message.
        self._api_key = api_key

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        response_schema: dict[str, Any] | None = None,
    ) -> LLMResult:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0,
            "max_tokens": self.max_tokens,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if response_schema:
            # Structured output. `strict` makes the provider constrain decoding
            # to the schema, so the reply is valid JSON with the right fields.
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "diagnosis", "strict": True, "schema": response_schema},
            }
        try:
            resp = httpx.post(
                f"{self.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                json=payload,
                timeout=self.timeout_s,
            )
        except httpx.HTTPError as exc:
            raise ProviderError(f"{self.name}: request failed ({type(exc).__name__})") from exc

        if resp.status_code == 401:
            raise ProviderError(f"{self.name}: the API key was rejected (401)")
        if resp.status_code == 429:
            raise ProviderError(f"{self.name}: rate limited by the provider (429)")
        if resp.status_code >= 400:
            # The body can carry a useful message, but it can also be long HTML.
            # Trim it and never echo headers.
            raise ProviderError(f"{self.name}: HTTP {resp.status_code}: {resp.text[:300]}")
        try:
            body = resp.json()
        except ValueError as exc:
            raise ProviderError(f"{self.name}: response was not JSON") from exc

        choices = body.get("choices") or []
        if not choices:
            raise ProviderError(f"{self.name}: response contained no choices")
        message = choices[0].get("message") or {}
        usage = body.get("usage") or {}

        calls: list[ToolCall] = []
        for raw in message.get("tool_calls") or []:
            function = raw.get("function") or {}
            raw_args = function.get("arguments")
            if isinstance(raw_args, str):
                try:
                    parsed = json.loads(raw_args) if raw_args.strip() else {}
                except ValueError:
                    parsed = {"__unparsed_arguments": raw_args[:300]}
            else:
                parsed = raw_args or {}
            calls.append(
                ToolCall(
                    id=str(raw.get("id") or f"call_{len(calls)}"),
                    name=str(function.get("name") or ""),
                    arguments=parsed if isinstance(parsed, dict) else {},
                )
            )

        return LLMResult(
            content=message.get("content"),
            tool_calls=calls,
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
        )


class MockProvider:
    """A deterministic stand-in that behaves like a model, not like a stub.

    It asks for two tools in sequence and then answers from the fixture data, so
    the demo exercises the whole loop - tool dispatch, the round cap, structured
    validation - with no key and no network. Its answers reference facts that
    the tools really returned, which is what makes it useful for developing the
    UI and the dashboard without spending tokens.
    """

    name = "mock"
    model = "mock-diagnose-v1"

    def __init__(self, namespace: str = "agent-dev") -> None:
        from . import fixtures

        self.namespace = namespace
        self._fixtures = fixtures
        # Pick the sickest pod from the fixture, rather than hardcoding a name
        # that would drift the moment the fixture changes.
        self._sick_pod = next(
            (p["name"] for p in fixtures.PODS.get(namespace, []) if p.get("restarts") or p.get("ready", "").startswith("0/")),
            "worker-5b7c9d4f6-hq2zt",
        )
        self._sick_container = "worker"

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        response_schema: dict[str, Any] | None = None,
    ) -> LLMResult:
        tool_messages = [m for m in messages if m.get("role") == "tool"]
        tool_names = [m.get("name") for m in tool_messages]
        # Token counts are estimated so the metric has something real to plot.
        prompt_tokens = sum(len(str(m.get("content") or "")) for m in messages) // 4

        if "get_logs" not in tool_names:
            return LLMResult(
                content=None,
                tool_calls=[
                    ToolCall(
                        id="call_logs",
                        name="get_logs",
                        arguments={
                            "namespace": self.namespace,
                            "pod": self._sick_pod,
                            "container": self._sick_container,
                            "tail_lines": 40,
                        },
                    )
                ],
                prompt_tokens=prompt_tokens,
                completion_tokens=40,
            )
        if "get_events" not in tool_names:
            return LLMResult(
                content=None,
                tool_calls=[
                    ToolCall(
                        id="call_events",
                        name="get_events",
                        arguments={"namespace": self.namespace, "since_minutes": 60},
                    )
                ],
                prompt_tokens=prompt_tokens,
                completion_tokens=40,
            )

        diagnosis = {
            "severity": "critical",
            "summary": (
                f"Deployment worker has no ready replicas: {self._sick_pod} is in "
                "CrashLoopBackOff because it cannot connect to Redis."
            ),
            "root_cause": (
                "The worker's REDIS_URL points at redis:6380, but the redis Service listens on "
                "6379. Every start attempt raises ConnectionError, the process exits with code 1, "
                "and the kubelet backs off. Readiness never passes, so the Deployment stays at 0 "
                "available replicas and Prometheus sees no worker target."
            ),
            "evidence": [
                {
                    "fact": f"Pod {self._sick_pod} reports ready 0/1 with 7 restarts; last termination reason Error, exit code 1.",
                    "source": f"get_pods namespace={self.namespace}",
                },
                {
                    "fact": "Logs end with 'ConnectionError: Error 111 connecting to redis:6380. Connection refused.'",
                    "source": f"get_logs pod={self._sick_pod} container=worker tail_lines=40",
                },
                {
                    "fact": "Warning events: BackOff (7) and Unhealthy readiness probe 503 (41).",
                    "source": f"get_events namespace={self.namespace} since_minutes=60",
                },
                {
                    "fact": "Deployment worker: desired 1, ready 0, condition ProgressDeadlineExceeded.",
                    "source": f"get_deployment namespace={self.namespace} name=worker",
                },
                {
                    "fact": "Prometheus target up=0 for job=worker, up=1 for job=api.",
                    "source": 'query_prometheus: up{namespace="agent-dev"}',
                },
            ],
            "suggested_actions": [
                {
                    "action": "Compare the worker's REDIS_URL with the port the redis Service actually exposes.",
                    "why": "The log line names port 6380; the rest of the platform uses 6379. This is the fault.",
                    "command": f"kubectl -n {self.namespace} get svc redis -o jsonpath='{{.spec.ports[0].port}}'",
                },
                {
                    "action": "Fix the value in the worker's ConfigMap and let ArgoCD sync it, or change it in Git and commit.",
                    "why": "The value lives in Git; editing the cluster directly would be reverted by selfHeal.",
                    "command": f"kubectl -n {self.namespace} get cm worker -o yaml | grep REDIS_URL",
                },
                {
                    "action": "Watch the pod reach 1/1 and the Deployment reach 1 available replica.",
                    "why": "Readiness passing is the proof the fix landed, not the pod merely starting.",
                    "command": f"kubectl -n {self.namespace} rollout status deploy/worker --timeout=120s",
                },
            ],
            "confidence": 0.82,
            "affected_services": ["worker", "redis"],
        }
        return LLMResult(
            content=json.dumps(diagnosis),
            prompt_tokens=prompt_tokens,
            completion_tokens=320,
        )


def build_provider(
    provider: str,
    model: str = "",
    api_key: str = "",
    base_url: str = "",
    timeout_s: float = 30.0,
    namespace: str = "agent-dev",
) -> Provider:
    """Construct the provider named by LLM_PROVIDER.

    Unknown values raise instead of silently falling back to mock: a typo that
    quietly produces fake diagnoses is worse than a failed startup.
    """
    name = (provider or "mock").strip().lower()
    if name == "mock":
        return MockProvider(namespace=namespace)
    if name in {"gemini", "nvidia"}:
        resolved_url = base_url or (GEMINI_BASE_URL if name == "gemini" else NVIDIA_BASE_URL)
        resolved_model = model or DEFAULT_MODELS[name]
        return OpenAICompatProvider(
            name=name,
            base_url=resolved_url,
            model=resolved_model,
            api_key=api_key or os.getenv("LLM_API_KEY", ""),
            timeout_s=timeout_s,
        )
    raise ProviderError(f"unknown LLM_PROVIDER {provider!r}: expected mock, gemini or nvidia")

