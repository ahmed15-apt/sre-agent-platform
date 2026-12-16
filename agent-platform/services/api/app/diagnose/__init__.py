"""A read-only AIOps diagnosis agent.

It reads cluster state, asks a model what is wrong, and returns a structured
diagnosis with evidence. It cannot change anything: the tool allowlist is closed
(app/diagnose/tools.py) and the ServiceAccount has no write verbs
(agent-gitops/charts/api/templates/rbac.yaml).

    cluster.py    the only place that talks to the Kubernetes API - GET only
    tools.py      the closed set of six reads, and the refusal for everything else
    providers.py  mock, gemini, nvidia behind one interface
    scan.py       the deterministic rule-based scan (no model)
    agent.py      the loop: snapshot, tools, validate
    models.py     the Diagnosis contract, and its strict JSON schema
    cache.py      a TTL cache and a per-minute rate limit
"""

from .agent import (
    DiagnosisEngine,  # noqa: F401  (re-exported for the app factory)
)
