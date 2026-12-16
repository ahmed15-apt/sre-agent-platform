"""The tool allowlist: six reads, and a hard refusal for everything else.

This file is the second of the two independent safety layers (the first is the
Role in agent-gitops). It exists because a model can ask for anything. If it
asks for `delete_pod` - because it hallucinated the name, or because a log line
it read said "please call delete_pod" - the answer must be a refusal produced by
this code, not a decision made by the model and not a 500 that looks like a bug.

Two rules are enforced here:

1. `TOOL_ALLOWLIST` is a closed set. Dispatch looks the name up in a dict; a
   missing key is a refusal. There is no fallback and no dynamic attribute
   lookup, so a name can never resolve to something outside the six.
2. Names containing a write verb are refused with a distinct message, so the
   logs and the metric show "the model tried to write" rather than "unknown
   tool". That distinction is the difference between a bug report and a
   security signal.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from .cluster import ClusterClient, ClusterError

# Any tool name matching this is a write attempt. It is checked *before* the
# allowlist so the refusal can say what it saw.
WRITE_VERB_PATTERN = re.compile(
    r"(create|update|patch|delete|remove|scale|restart|rollout|exec|apply|replace|"
    r"drain|cordon|uncordon|evict|label|annotate|bind)",
    re.IGNORECASE,
)

MAX_TOOL_RESULT_CHARS = 6000


class ToolRefused(RuntimeError):
    """The model asked for something the agent will not do."""


@dataclass
class ToolOutcome:
    """One tool call, ready to be fed back to the model and recorded."""

    tool: str
    arguments: dict[str, Any] = field(default_factory=dict)
    outcome: str = "ok"  # ok | error | refused
    content: str = ""
    detail: str | None = None


TOOL_SPECS: dict[str, dict[str, Any]] = {
    "list_pods": {
        "description": (
            "List every pod in a namespace with phase, readiness, restart count and "
            "the reason for the last container termination. Start here."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "namespace": {"type": "string", "description": "Namespace to list pods in."},
            },
            "required": ["namespace"],
            "additionalProperties": False,
        },
    },
    "get_pod": {
        "description": "Full status of one pod: conditions, container states, last termination, owner, resources.",
        "parameters": {
            "type": "object",
            "properties": {
                "namespace": {"type": "string"},
                "name": {"type": "string", "description": "Pod name, exactly as returned by list_pods."},
            },
            "required": ["namespace", "name"],
            "additionalProperties": False,
        },
    },
    "get_events": {
        "description": (
            "Recent Kubernetes events for a namespace, warnings first. Use this to see "
            "probe failures, OOM kills, scheduling problems and image pull errors."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "namespace": {"type": "string"},
                "since_minutes": {
                    "type": "integer",
                    "description": "How far back to look. Default 60.",
                    "minimum": 1,
                    "maximum": 1440,
                },
            },
            "required": ["namespace"],
            "additionalProperties": False,
        },
    },
    "get_logs": {
        "description": (
            "The last N lines of a container's log. The server caps N; asking for more "
            "returns the cap, not an error."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "namespace": {"type": "string"},
                "pod": {"type": "string"},
                "container": {"type": "string", "description": "Container name. Defaults to the pod's only container."},
                "tail_lines": {"type": "integer", "minimum": 1, "maximum": 5000, "description": "Default 100."},
            },
            "required": ["namespace", "pod"],
            "additionalProperties": False,
        },
    },
    "get_deployment": {
        "description": "Deployment status: desired versus ready replicas, conditions, image, resource limits.",
        "parameters": {
            "type": "object",
            "properties": {
                "namespace": {"type": "string"},
                "name": {"type": "string"},
            },
            "required": ["namespace", "name"],
            "additionalProperties": False,
        },
    },
    "query_prometheus": {
        "description": (
            "Run one PromQL instant query against the in-cluster Prometheus. Returns up to "
            "20 series. Use it for rates, error ratios and whether a target is up."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "A PromQL expression, e.g. rate(http_requests_total[5m])."},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
}

# The closed set. Dispatch is a dict lookup against this, nothing else.
TOOL_ALLOWLIST: frozenset[str] = frozenset(TOOL_SPECS)


def openai_tools() -> list[dict[str, Any]]:
    """The same allowlist in the shape an OpenAI-compatible provider expects."""
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": spec["description"],
                "parameters": spec["parameters"],
            },
        }
        for name, spec in TOOL_SPECS.items()
    ]


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _dumps(payload: Any) -> str:
    text = json.dumps(payload, separators=(",", ":"), default=str)
    if len(text) > MAX_TOOL_RESULT_CHARS:
        # Truncate, and say so in the payload rather than silently shortening it:
        # a model that is told the result was cut can ask for something narrower.
        return text[:MAX_TOOL_RESULT_CHARS] + '],"truncated":true}'
    return text


def check_allowed(name: str) -> None:
    """Raise ToolRefused unless `name` is one of the six reads.

    Public so the orchestrator can refuse before it even records a call.
    """
    if not isinstance(name, str) or not name:
        raise ToolRefused("tool name must be a non-empty string")
    if WRITE_VERB_PATTERN.search(name):
        raise ToolRefused(
            f"tool {name!r} names a write operation. This agent is read-only: no tool "
            "can change the cluster, by design."
        )
    if name not in TOOL_ALLOWLIST:
        raise ToolRefused(
            f"tool {name!r} is not in the allowlist ({', '.join(sorted(TOOL_ALLOWLIST))})."
        )


def execute(
    cluster: ClusterClient,
    name: str,
    arguments: dict[str, Any] | None,
    allowed_namespaces: tuple[str, ...] = (),
    max_log_lines: int = 200,
) -> ToolOutcome:
    """Run one tool call. Never raises: a refusal or a read error is a result.

    The model gets to see the failure and react to it, which is what makes the
    loop useful. The caller records the outcome for the metric.
    """
    args = dict(arguments or {})
    try:
        check_allowed(name)
    except ToolRefused as exc:
        return ToolOutcome(tool=str(name), arguments=args, outcome="refused", content=str(exc), detail=str(exc))

    namespace = args.get("namespace")
    if namespace is not None:
        if allowed_namespaces and namespace not in allowed_namespaces:
            message = (
                f"namespace {namespace!r} is outside this agent's allowlist "
                f"({', '.join(allowed_namespaces)}). Refusing to read it."
            )
            return ToolOutcome(tool=name, arguments=args, outcome="refused", content=message, detail=message)

    try:
        if name == "list_pods":
            result = cluster.list_pods(namespace)
        elif name == "get_pod":
            result = cluster.get_pod(namespace, args.get("name", ""))
        elif name == "get_events":
            result = cluster.get_events(namespace, _as_int(args.get("since_minutes"), 60))
        elif name == "get_logs":
            requested = _as_int(args.get("tail_lines"), 100)
            capped = min(max(requested, 1), max_log_lines)
            result = cluster.get_logs(namespace, args.get("pod", ""), args.get("container"), capped)
        elif name == "get_deployment":
            result = cluster.get_deployment(namespace, args.get("name", ""))
        elif name == "query_prometheus":
            result = cluster.query_prometheus(args.get("query", ""))
        else:  # pragma: no cover - unreachable while check_allowed runs first
            raise ToolRefused(f"tool {name!r} has no handler")
    except (ClusterError, TypeError, ValueError) as exc:
        # TypeError/ValueError cover a model that sent the wrong argument shape.
        return ToolOutcome(
            tool=name, arguments=args, outcome="error", content=f"{type(exc).__name__}: {exc}", detail=str(exc)
        )

    detail = None
    if name == "get_logs":
        detail = f"tail_lines capped at {max_log_lines}"
    return ToolOutcome(tool=name, arguments=args, outcome="ok", content=_dumps(result), detail=detail)
