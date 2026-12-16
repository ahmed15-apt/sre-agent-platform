"""The diagnosis loop: snapshot, tools, model, validated answer.

The shape is deliberately boring, because every part of it is a guard rail:

    snapshot -> [model -> tool -> result] * N -> structured conclusion

`N` is capped, the wall clock is capped, and the conclusion is validated against
a Pydantic model before anything is returned. A model that loops, stalls, or
invents a field fails in a way a human can read, instead of returning a
plausible paragraph that happens to be wrong.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any

from pydantic import ValidationError

from ..metrics import DIAGNOSE_DURATION, DIAGNOSE_REQUESTS, LLM_TOKENS, TOOL_CALLS
from . import scan, tools
from .cache import RateLimiter, TTLCache
from .cluster import ClusterClient, ClusterError, validate_namespace
from .models import (
    Diagnosis,
    DiagnoseResponse,
    ScanResponse,
    ToolCallRecord,
    diagnosis_json_schema,
)
from .providers import Provider, ProviderError

log = logging.getLogger("agent.diagnose")

SYSTEM_PROMPT = """You are a Kubernetes diagnosis agent embedded in a small \
platform. A human on call has asked you what is wrong.

You are read-only. You cannot change the cluster, and you must not claim to have \
changed it, restarted anything, or applied a fix. Your job is to find the cause \
and tell a human what to do about it.

Rules:
- Use the tools. Do not guess at cluster state you have not read. The snapshot in \
the first message is a starting point, not the whole story.
- Every fact in `evidence` must come from a tool result. Put the tool and the \
arguments you used in `source`, e.g. "get_logs pod=api-7d9f container=api".
- `root_cause` explains the mechanism. "The pod is restarting" is a symptom; \
"the pod restarts because its Redis URL names port 6380" is a cause.
- `suggested_actions` are for a human to run. Order them so the first one is the \
cheapest check that confirms or kills your hypothesis.
- `confidence` is your honest estimate. Use a low number when the evidence is thin.
- `affected_services` lists which of web, api, redis and worker this diagnosis is
  about. Leave it empty when the finding is not specific to one of them.
- severity: info = healthy or cosmetic, warning = degraded but serving, \
critical = user-visible failure or data at risk.
- If the evidence does not support a conclusion, say so in `summary`, set \
confidence below 0.4, and make the first suggested action a way to gather more.
- Never include credentials, tokens or secret values, even if you see them.

Answer with JSON matching the provided schema and nothing else."""

CONCLUDE_PROMPT = (
    "Tool budget exhausted. Conclude now using only what you have already read. "
    "Return the JSON diagnosis and nothing else. If the evidence is incomplete, "
    "say that in the summary and lower the confidence."
)

MAX_QUESTION_CHARS = 500


class DiagnoseError(RuntimeError):
    """Base class for everything the endpoint turns into a status code."""


class NamespaceNotAllowed(DiagnoseError):
    pass


class RateLimited(DiagnoseError):
    def __init__(self, retry_after: int) -> None:
        super().__init__(f"rate limited; retry in {retry_after}s")
        self.retry_after = retry_after


class DiagnoseTimeout(DiagnoseError):
    pass


class InvalidOutput(DiagnoseError):
    pass


def _parse_diagnosis(content: str | None) -> Diagnosis | None:
    """Turn the model's text into a Diagnosis, or None if it is not one."""
    if not content:
        return None
    text = content.strip()
    # Models wrap JSON in fences even when told not to. Strip, then parse.
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if isinstance(data, dict) and isinstance(data.get("diagnosis"), dict):
        data = data["diagnosis"]
    try:
        return Diagnosis.model_validate(data)
    except ValidationError:
        return None


class DiagnosisEngine:
    """One engine per process, built from settings, shared across requests."""

    def __init__(
        self,
        cluster: ClusterClient,
        provider: Provider,
        *,
        max_rounds: int = 4,
        max_log_lines: int = 200,
        allowed_namespaces: tuple[str, ...] = (),
        timeout_s: float = 30.0,
        cache_ttl_s: float = 60.0,
        rate_limit_per_minute: int = 6,
        default_namespace: str = "default",
    ) -> None:
        self.cluster = cluster
        self.provider = provider
        self.max_rounds = max(1, min(int(max_rounds), 10))
        self.max_log_lines = max(10, min(int(max_log_lines), 2000))
        self.allowed_namespaces = tuple(allowed_namespaces)
        self.timeout_s = float(timeout_s)
        self.default_namespace = default_namespace
        self.cache = TTLCache(cache_ttl_s)
        self.limiter = RateLimiter(rate_limit_per_minute)
        self._schema = diagnosis_json_schema()
        # The status page shows the last few diagnoses. A bounded deque, because
        # this is a convenience for a human, not a record: the log is the record.
        self._recent: deque[dict[str, Any]] = deque(maxlen=20)
        self._recent_lock = threading.Lock()

    # -- public ------------------------------------------------------------
    def run(self, namespace: str | None = None, question: str | None = None) -> DiagnoseResponse:
        """Diagnose. Records exactly one outcome and one duration, on every path."""
        started = time.perf_counter()
        outcome = "error"
        try:
            response, outcome = self._run(namespace, question)
            return response
        except RateLimited:
            outcome = "rate_limited"
            raise
        except DiagnoseTimeout:
            outcome = "timeout"
            raise
        except NamespaceNotAllowed:
            outcome = "bad_request"
            raise
        except ClusterError:
            outcome = "cluster_error"
            raise
        except ProviderError:
            outcome = "provider_error"
            raise
        except InvalidOutput:
            outcome = "invalid_output"
            raise
        finally:
            DIAGNOSE_DURATION.labels(outcome=outcome).observe(time.perf_counter() - started)
            DIAGNOSE_REQUESTS.labels(outcome=outcome).inc()

    def health(self, namespace: str | None = None) -> ScanResponse:
        """The rule-based scan. No model, no cache, no rate limit."""
        target = self._resolve_namespace(namespace)
        snapshot = scan.collect(self.cluster, target)
        return ScanResponse(
            namespace=target,
            provider=self.provider.name,
            healthy=snapshot.healthy,
            findings=snapshot.findings,
        )

    def recent_diagnoses(self, limit: int = 5) -> list[dict[str, Any]]:
        """Newest first. Safe to call from the request thread."""
        with self._recent_lock:
            items = list(self._recent)
        items.reverse()
        return items[: max(0, limit)]

    def _record(self, diagnosis: Diagnosis, namespace: str) -> None:
        entry = {
            "severity": diagnosis.severity.value,
            "summary": diagnosis.summary,
            "at": datetime.now(timezone.utc).isoformat(),
            "namespace": namespace,
            # A mock diagnosis is fixture output, not an observation. It is kept
            # so the demo has something to show, and marked so the status page
            # can say so and refuse to treat it as a live finding.
            "sample": self.provider.name == "mock",
            "affected": list(diagnosis.affected_services),
        }
        with self._recent_lock:
            self._recent.append(entry)

    # -- internals ---------------------------------------------------------
    def _resolve_namespace(self, namespace: str | None) -> str:
        target = (namespace or self.default_namespace or "default").strip()
        try:
            validate_namespace(target)
        except ClusterError as exc:
            raise NamespaceNotAllowed(str(exc)) from exc
        if self.allowed_namespaces and target not in self.allowed_namespaces:
            raise NamespaceNotAllowed(
                f"namespace {target!r} is outside this agent's allowlist "
                f"({', '.join(self.allowed_namespaces)})"
            )
        return target

    def _cache_key(self, namespace: str, question: str) -> str:
        # Namespace-scoped, plus a hash of the question: two different questions
        # about the same namespace must not share an answer.
        digest = hashlib.sha256(question.strip().lower().encode("utf-8")).hexdigest()[:12]
        return f"{namespace}:{digest}"

    def _call(
        self,
        messages: list[dict[str, Any]],
        *,
        use_tools: bool = True,
        schema: bool = False,
    ) -> Any:
        result = self.provider.complete(
            messages,
            tools=tools.openai_tools() if use_tools else None,
            response_schema=self._schema if schema else None,
        )
        if result.prompt_tokens or result.completion_tokens:
            LLM_TOKENS.labels(provider=self.provider.name, kind="prompt").inc(result.prompt_tokens)
            LLM_TOKENS.labels(provider=self.provider.name, kind="completion").inc(result.completion_tokens)
        return result

    def _conclude(self, messages: list[dict[str, Any]]) -> Diagnosis:
        """Ask once more, with no tools and the schema enforced."""
        result = self._call(
            [*messages, {"role": "user", "content": CONCLUDE_PROMPT}],
            use_tools=False,
            schema=True,
        )
        diagnosis = _parse_diagnosis(result.content)
        if diagnosis is None:
            raise InvalidOutput(
                "the model did not return a diagnosis that matches the schema; "
                "see the api log for the outcome and try again"
            )
        return diagnosis

    def _run(self, namespace: str | None, question: str | None) -> tuple[DiagnoseResponse, str]:
        decision = self.limiter.check()
        if not decision.allowed:
            raise RateLimited(decision.retry_after_seconds)

        target = self._resolve_namespace(namespace)
        asked = (question or "").strip()[:MAX_QUESTION_CHARS]

        key = self._cache_key(target, asked)
        cached = self.cache.get(key)
        if cached is not None:
            return cached.model_copy(update={"cached": True}), "cached"

        deadline = time.monotonic() + self.timeout_s
        snapshot = scan.collect(self.cluster, target)

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    f"namespace: {target}\n"
                    f"question: {asked or '(none - find what is wrong in this namespace)'}\n\n"
                    f"Snapshot taken just now by the rule-based scan:\n{snapshot.as_prompt()}"
                ),
            },
        ]

        records: list[ToolCallRecord] = []
        notes: list[str] = []
        prompt_tokens = 0
        completion_tokens = 0
        rounds = 0
        diagnosis: Diagnosis | None = None

        while rounds < self.max_rounds:
            if time.monotonic() > deadline:
                raise DiagnoseTimeout(
                    f"diagnosis exceeded its {self.timeout_s:.0f}s budget after {rounds} round(s)"
                )
            result = self._call(messages)
            prompt_tokens += result.prompt_tokens
            completion_tokens += result.completion_tokens
            rounds += 1

            if not result.tool_calls:
                diagnosis = _parse_diagnosis(result.content)
                if diagnosis is not None:
                    break
                # The model answered in prose, or in JSON that does not match the
                # schema. One repair attempt, schema-enforced, no tools.
                notes.append("the first answer did not match the schema; asked again with it enforced")
                diagnosis = self._conclude(messages)
                break

            messages.append(
                {
                    "role": "assistant",
                    "content": result.content or "",
                    "tool_calls": [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
                        }
                        for call in result.tool_calls
                    ],
                }
            )
            for call in result.tool_calls:
                outcome = tools.execute(
                    self.cluster,
                    call.name,
                    call.arguments,
                    allowed_namespaces=self.allowed_namespaces,
                    max_log_lines=self.max_log_lines,
                )
                # Cardinality guard: an unknown name collapses to one label value.
                label = call.name if call.name in tools.TOOL_ALLOWLIST else "not_allowed"
                TOOL_CALLS.labels(tool=label, outcome=outcome.outcome).inc()
                log.info(
                    "tool_call",
                    extra={
                        "fields": {
                            "event": "tool_call",
                            "tool": call.name,
                            "outcome": outcome.outcome,
                            "arguments": outcome.arguments,
                            "namespace": target,
                        }
                    },
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "name": call.name,
                        "content": outcome.content,
                    }
                )
                records.append(
                    ToolCallRecord(
                        tool=call.name,
                        arguments=outcome.arguments,
                        outcome=outcome.outcome,
                        detail=outcome.detail,
                    )
                )
        else:
            notes.append(
                f"tool budget of {self.max_rounds} round(s) reached; asked for a conclusion without tools"
            )
            diagnosis = self._conclude(messages)

        if diagnosis is None:  # defensive: every branch above either breaks or raises
            raise InvalidOutput("no diagnosis was produced")

        if snapshot.healthy and diagnosis.severity.value != "info":
            notes.append(
                "the rule-based scan found nothing; the severity comes from the model, so check the evidence"
            )

        response = DiagnoseResponse(
            diagnosis=diagnosis,
            namespace=target,
            provider=self.provider.name,
            model=self.provider.model,
            cached=False,
            rounds=rounds,
            tool_calls=records,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            notes=notes,
        )
        self.cache.put(key, response)
        self._record(diagnosis, target)
        return response, "success"
