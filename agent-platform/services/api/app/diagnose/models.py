"""The contract between the model and this service.

The model never returns prose that a human has to interpret. It returns JSON
that matches `Diagnosis` below, and this service validates it before it leaves
the process. If the model returns something else, the request fails loudly
instead of shipping a confident-sounding paragraph with no facts behind it.

The same schema is sent to the provider as a strict JSON schema (see
`diagnosis_json_schema`), so a provider that supports structured output is
constrained at generation time as well as validated afterwards.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Severity(str, Enum):
    """How loudly a human should care. Three values, no synonyms."""

    info = "info"
    warning = "warning"
    critical = "critical"


class Evidence(BaseModel):
    """One concrete fact the diagnosis rests on, and where it came from.

    `source` is not decoration: a diagnosis whose evidence cannot be traced back
    to a tool result is a guess, and the reviewer needs to know which is which.
    """

    model_config = ConfigDict(extra="forbid")

    fact: str = Field(description="A concrete observation, not an interpretation.")
    source: str = Field(
        description=(
            "Where the fact came from, e.g. 'get_pods namespace=agent-dev', "
            "'get_logs pod=api-7d9f container=api', "
            "'prometheus: rate(http_requests_total[5m])'."
        )
    )


class SuggestedAction(BaseModel):
    """One step a human can take. Ordered by position in the list.

    The agent does not run these. Every action is written for a person to read,
    decide on, and execute with their own credentials.
    """

    model_config = ConfigDict(extra="forbid")

    action: str = Field(description="What to do, in one imperative sentence.")
    why: str = Field(description="Why this addresses the root cause.")
    command: str | None = Field(
        default=None,
        description="An optional command the human can run to verify or apply the fix.",
    )


class Diagnosis(BaseModel):
    """The structured answer. Every field is required except the meta ones.

    `confidence` is the model's own estimate. It is deliberately included: a
    diagnosis that says 0.3 is telling the reader to go and check, and hiding
    that number would be the dishonest option.
    """

    model_config = ConfigDict(extra="forbid")

    severity: Severity
    summary: str = Field(min_length=1, max_length=400, description="One sentence a human reads first.")
    root_cause: str = Field(
        min_length=1,
        max_length=1200,
        description="The mechanism, not the symptom. 'The pod restarts because ...'",
    )
    evidence: list[Evidence] = Field(min_length=1, max_length=20)
    suggested_actions: list[SuggestedAction] = Field(min_length=1, max_length=10)
    confidence: float = Field(ge=0.0, le=1.0)
    # Which of the four services the diagnosis is actually about, so the status
    # page can colour those nodes instead of guessing from the prose. Empty is a
    # valid answer: "the cluster is fine" is not about one service.
    affected_services: list[str] = Field(default_factory=list, max_length=6)

    @field_validator("severity", mode="before")
    @classmethod
    def _normalise_severity(cls, value: Any) -> Any:
        # Models like to send "CRITICAL" or "Critical". Accept it, then store the
        # canonical lowercase value so the metric labels stay low-cardinality.
        if isinstance(value, str):
            return value.strip().lower()
        return value


class DiagnoseRequest(BaseModel):
    """Body of POST /diagnose. Both fields are optional on purpose: a bare POST
    is the common case ("just tell me what is wrong")."""

    model_config = ConfigDict(extra="forbid")

    namespace: str | None = Field(
        default=None,
        max_length=63,
        description="Namespace to inspect. Defaults to the namespace the api runs in.",
    )
    question: str | None = Field(
        default=None,
        max_length=500,
        description="Optional free text, e.g. 'why did the checkout latency jump?'",
    )


class ToolCallRecord(BaseModel):
    """What the service did with one tool call, kept for the response and logs."""

    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    outcome: str
    detail: str | None = None


class DiagnoseResponse(BaseModel):
    """What POST /diagnose returns. The diagnosis, plus how it was produced.

    The meta fields exist so a reviewer can tell a cached answer from a fresh
    one, and a mock answer from a model answer, without reading logs.
    """

    diagnosis: Diagnosis
    namespace: str
    provider: str
    model: str
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    cached: bool = False
    rounds: int = 0
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    notes: list[str] = Field(default_factory=list)


class Finding(BaseModel):
    """One rule-based finding from GET /diagnose/health (no model involved)."""

    severity: Severity
    kind: str
    resource: str
    message: str


class ScanResponse(BaseModel):
    """What GET /diagnose/health returns: the deterministic scan only."""

    namespace: str
    provider: str
    healthy: bool
    findings: list[Finding] = Field(default_factory=list)
    scanned_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


def _strictify(node: Any) -> Any:
    """Make a Pydantic JSON schema acceptable to OpenAI-style strict mode.

    Strict structured output requires `additionalProperties: false` on every
    object and every property listed in `required`. Doing it here, from the
    Pydantic model, means the schema the provider enforces and the model the
    service validates cannot drift apart.
    """
    if isinstance(node, dict):
        out = {key: _strictify(value) for key, value in node.items()}
        if out.get("type") == "object" and "properties" in out:
            out["additionalProperties"] = False
            out["required"] = list(out["properties"].keys())
        return out
    if isinstance(node, list):
        return [_strictify(item) for item in node]
    return node


def diagnosis_json_schema() -> dict[str, Any]:
    """The strict JSON schema for `Diagnosis`, sent to the provider."""
    return _strictify(Diagnosis.model_json_schema())
