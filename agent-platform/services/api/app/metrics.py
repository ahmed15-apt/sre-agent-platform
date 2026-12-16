"""Prometheus metrics.

Naming follows the Prometheus conventions: a unit suffix, a _total counter
suffix, and labels that stay low-cardinality. `route` is the *template* path
("/work"), never the raw URL, so a crawler cannot explode the series count.
"""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

# Latency buckets are chosen around the SLO threshold (300 ms) so the
# histogram can answer "what fraction of requests were under 300 ms".
LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 2.5, 5.0)

REQUEST_COUNT = Counter(
    "http_requests_total",
    "Total HTTP requests handled.",
    ["route", "method", "status"],
)

REQUEST_LATENCY = Histogram(
    "http_request_duration_seconds",
    "HTTP request latency in seconds.",
    ["route", "method"],
    buckets=LATENCY_BUCKETS,
)

REQUESTS_IN_FLIGHT = Gauge(
    "http_requests_in_flight",
    "HTTP requests currently being handled.",
)

# --- Business metrics -------------------------------------------------------
# These describe the work the service does, not the HTTP plumbing. They are what
# makes a dashboard useful to someone who is not reading Go/Python traces.
WORK_TOTAL = Counter(
    "agent_work_requests_total",
    "Simulated units of work completed, by outcome.",
    ["outcome"],
)

WORK_UNITS = Counter(
    "agent_work_units_total",
    "Simulated business units processed.",
    ["outcome"],
)

WORK_LATENCY = Histogram(
    "agent_work_duration_seconds",
    "Time spent on simulated work, excluding HTTP overhead.",
    ["outcome"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0),
)

WORK_IN_PROGRESS = Gauge(
    "agent_work_in_progress",
    "Simulated work items currently being processed.",
)

READY = Gauge(
    "agent_ready",
    "1 when the readiness check passes, 0 otherwise.",
)

BUILD_INFO = Gauge(
    "agent_build_info",
    "Always 1. Carries the build identity as labels.",
    ["version", "environment"],
)

# --- AIOps diagnosis --------------------------------------------------------
# `outcome` is a closed set produced by the engine: success, cached,
# rate_limited, cluster_error, provider_error, invalid_output, timeout.
DIAGNOSE_REQUESTS = Counter(
    "diagnose_requests_total",
    "Diagnosis requests, by outcome. Includes cache hits, so success is not traffic.",
    ["outcome"],
)

# Wide buckets: a tool-calling loop with a real model takes seconds, not
# milliseconds, and the interesting question is "how many took over 20s".
DIAGNOSE_DURATION = Histogram(
    "diagnose_duration_seconds",
    "End-to-end diagnosis time, including every model round and tool call.",
    ["outcome"],
    buckets=(0.1, 0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 30.0, 60.0),
)

LLM_TOKENS = Counter(
    "llm_tokens_total",
    "Tokens billed by the provider, split into prompt and completion.",
    ["provider", "kind"],
)

# `tool` is the allowlisted name, or the literal "not_allowed" for anything the
# model asked for that is not one of the six reads. Using the raw name would let
# a hallucinating model create unbounded series; the outcome label already
# records that a refusal happened, and the name goes to the log line.
TOOL_CALLS = Counter(
    "tool_calls_total",
    "Tool calls made by the model, by tool and outcome.",
    ["tool", "outcome"],
)


def init_build_info(version: str, environment: str) -> None:
    BUILD_INFO.labels(version=version, environment=environment).set(1)
