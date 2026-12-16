"""The deterministic scan behind GET /diagnose/health.

No model, no key, no network beyond the cluster reads. It exists for two
reasons: a health endpoint that needs a paid API key is not a health endpoint,
and a rule-based scan gives the model a starting point instead of making it ask
for the same four things every time.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from .cluster import ClusterClient, ClusterError
from .models import Finding, Severity

# Event reasons that mean "something is wrong", as opposed to the Normal churn
# every namespace produces.
PROBLEM_REASONS = {
    "BackOff",
    "CrashLoopBackOff",
    "Unhealthy",
    "FailedMount",
    "FailedScheduling",
    "FailedAttachVolume",
    "ImagePullBackOff",
    "ErrImagePull",
    "OOMKilling",
    "Evicted",
    "Preempted",
}

SNAPSHOT_CHARS = 6000


@dataclass
class Snapshot:
    """What the agent knows before the model says anything."""

    namespace: str
    pods: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def healthy(self) -> bool:
        return not any(f.severity in {Severity.warning, Severity.critical} for f in self.findings)

    def as_prompt(self) -> str:
        """A compact text block for the first user message.

        The pods and events are already summarised by the cluster client, so this
        is a JSON dump of small dicts, cut at a fixed size. A snapshot that fills
        the context window would leave no room for the tools to add anything.
        """
        payload = {
            "namespace": self.namespace,
            "pods": self.pods,
            "events": self.events[:25],
            "rule_findings": [f.model_dump() for f in self.findings],
            "read_errors": self.errors,
        }
        text = json.dumps(payload, separators=(",", ":"), default=str)
        return text[:SNAPSHOT_CHARS]


def scan_pods(pods: list[dict[str, Any]]) -> list[Finding]:
    findings: list[Finding] = []
    for pod in pods:
        name = str(pod.get("name"))
        ready = str(pod.get("ready", ""))
        restarts = int(pod.get("restarts") or 0)
        phase = str(pod.get("phase") or "")

        if phase not in {"Running", "Succeeded"}:
            findings.append(
                Finding(severity=Severity.warning, kind="pod_phase", resource=name, message=f"pod is {phase or 'in an unknown phase'}")
            )
        if ready.startswith("0/"):
            severity = Severity.critical if restarts > 0 else Severity.warning
            findings.append(
                Finding(
                    severity=severity,
                    kind="not_ready",
                    resource=name,
                    message=f"pod reports ready {ready} with {restarts} restarts",
                )
            )
        elif restarts >= 3:
            findings.append(
                Finding(
                    severity=Severity.warning,
                    kind="restarts",
                    resource=name,
                    message=f"pod has restarted {restarts} times while still ready: flapping, not fixed",
                )
            )
        for container in pod.get("containers") or []:
            reason = container.get("last_state")
            if reason == "OOMKilled":
                findings.append(
                    Finding(
                        severity=Severity.critical,
                        kind="oom_killed",
                        resource=f"{name}/{container.get('name')}",
                        message="container was OOMKilled: the memory limit is below what it needs",
                    )
                )
    return findings


def scan_events(events: list[dict[str, Any]]) -> list[Finding]:
    findings: list[Finding] = []
    for event in events:
        reason = str(event.get("reason") or "")
        if event.get("type") != "Warning" and reason not in PROBLEM_REASONS:
            continue
        if reason not in PROBLEM_REASONS:
            continue
        findings.append(
            Finding(
                severity=Severity.warning,
                kind=f"event:{reason}",
                resource=str(event.get("object") or "unknown"),
                message=str(event.get("message") or "")[:300],
            )
        )
    return findings


def collect(cluster: ClusterClient, namespace: str, since_minutes: int = 60) -> Snapshot:
    """Read the two things the scan needs. A failed read is a finding, not a crash."""
    snapshot = Snapshot(namespace=namespace)
    try:
        snapshot.pods = cluster.list_pods(namespace)
    except ClusterError as exc:
        snapshot.errors.append(f"list_pods: {exc}")
    try:
        snapshot.events = cluster.get_events(namespace, since_minutes)
    except ClusterError as exc:
        snapshot.errors.append(f"get_events: {exc}")

    snapshot.findings = scan_pods(snapshot.pods) + scan_events(snapshot.events)
    for error in snapshot.errors:
        snapshot.findings.append(
            Finding(severity=Severity.warning, kind="read_error", resource=namespace, message=error)
        )
    return snapshot
