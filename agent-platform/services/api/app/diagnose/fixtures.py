"""Fixture cluster state, used by mock mode.

Two jobs:

1. `MockClusterClient` serves this data instead of talking to the Kubernetes
   API, so the whole diagnosis path runs end to end with no cluster, no token
   and no API key.
2. `MockProvider` builds its answer out of the same data, so the demo diagnosis
   is grounded in facts that the tools actually returned rather than a canned
   paragraph that happens to mention a pod.

The scenario is the one this platform really produces: a service pointed at a
Redis that is not there, so readiness never passes, the liveness probe eventually
kills the container, and it comes back in CrashLoopBackOff.
"""

from __future__ import annotations

from typing import Any

NAMESPACE = "agent-dev"

# Shapes match what app/diagnose/cluster.py returns, so the model cannot tell
# mock mode from a live cluster.
PODS: dict[str, list[dict[str, Any]]] = {
    NAMESPACE: [
        {
            "name": "web-6c9f7b8d5-2xvqn",
            "phase": "Running",
            "ready": "1/1",
            "restarts": 0,
            "node": "k3d-agent-dev-server-0",
            "age": "42m",
            "containers": [{"name": "web", "ready": True, "restarts": 0, "last_state": None}],
        },
        {
            "name": "api-7d9f6c8b4-w8klm",
            "phase": "Running",
            "ready": "1/1",
            "restarts": 0,
            "node": "k3d-agent-dev-server-0",
            "age": "42m",
            "containers": [{"name": "api", "ready": True, "restarts": 0, "last_state": None}],
        },
        {
            "name": "worker-5b7c9d4f6-hq2zt",
            "phase": "Running",
            "ready": "0/1",
            "restarts": 7,
            "node": "k3d-agent-dev-server-0",
            "age": "42m",
            "containers": [
                {
                    "name": "worker",
                    "ready": False,
                    "restarts": 7,
                    "last_state": {
                        "reason": "Error",
                        "exit_code": 1,
                        "finished_at": "2026-12-16T08:04:11Z",
                    },
                }
            ],
        },
        {
            "name": "redis-0",
            "phase": "Running",
            "ready": "1/1",
            "restarts": 0,
            "node": "k3d-agent-dev-server-0",
            "age": "42m",
            "containers": [{"name": "redis", "ready": True, "restarts": 0, "last_state": None}],
        },
    ]
}

POD_DETAIL: dict[str, dict[str, Any]] = {
    "worker-5b7c9d4f6-hq2zt": {
        "name": "worker-5b7c9d4f6-hq2zt",
        "namespace": NAMESPACE,
        "phase": "Running",
        "owner": "Deployment/worker",
        "node": "k3d-agent-dev-server-0",
        "conditions": [
            {"type": "Ready", "status": "False", "reason": "ContainersNotReady"},
            {"type": "PodScheduled", "status": "True", "reason": None},
        ],
        "containers": [
            {
                "name": "worker",
                "image": "ghcr.io/ahmed15-apt/agent-platform/worker:dev",
                "ready": False,
                "restarts": 7,
                "state": {"waiting": {"reason": "CrashLoopBackOff", "message": "back-off 5m0s"}},
                "last_state": {"terminated": {"reason": "Error", "exit_code": 1}},
                "resources": {"requests": {"cpu": "25m", "memory": "64Mi"}, "limits": {"cpu": "250m", "memory": "192Mi"}},
                "env_from": ["worker (ConfigMap)", "worker (Secret, optional)"],
            }
        ],
    }
}

EVENTS: dict[str, list[dict[str, Any]]] = {
    NAMESPACE: [
        {
            "type": "Warning",
            "reason": "BackOff",
            "object": "Pod/worker-5b7c9d4f6-hq2zt",
            "message": "Back-off restarting failed container worker in pod worker-5b7c9d4f6-hq2zt_agent-dev",
            "count": 7,
            "last_seen": "2026-12-16T08:09:31Z",
        },
        {
            "type": "Warning",
            "reason": "Unhealthy",
            "object": "Pod/worker-5b7c9d4f6-hq2zt",
            "message": "Readiness probe failed: HTTP probe failed with statuscode: 503",
            "count": 41,
            "last_seen": "2026-12-16T08:09:28Z",
        },
        {
            "type": "Warning",
            "reason": "FailedMount",
            "object": "Pod/worker-5b7c9d4f6-hq2zt",
            "message": "MountVolume.SetUp failed for volume kube-api-access: object was deleted",
            "count": 1,
            "last_seen": "2026-12-16T07:27:02Z",
        },
        {
            "type": "Normal",
            "reason": "Pulled",
            "object": "Pod/api-7d9f6c8b4-w8klm",
            "message": 'Container image "ghcr.io/ahmed15-apt/agent-platform/api:dev" already present on machine',
            "count": 1,
            "last_seen": "2026-12-16T07:27:05Z",
        },
    ]
}

LOGS: dict[str, str] = {
    "worker-5b7c9d4f6-hq2zt": "\n".join(
        [
            '{"ts":"2026-12-16T08:09:20.114Z","level":"info","logger":"agent.worker","msg":"worker_started","queue":"jobs","redis_url":"redis://redis:6380/0"}',
            '{"ts":"2026-12-16T08:09:20.118Z","level":"error","logger":"agent.worker","msg":"redis_unavailable","error":"ConnectionError: Error 111 connecting to redis:6380. Connection refused."}',
            '{"ts":"2026-12-16T08:09:20.119Z","level":"error","logger":"agent.worker","msg":"worker_fatal","error":"cannot consume from queue"}',
        ]
    )
}

DEPLOYMENTS: dict[str, dict[str, Any]] = {
    "worker": {
        "name": "worker",
        "namespace": NAMESPACE,
        "replicas": {"desired": 1, "ready": 0, "available": 0, "updated": 1},
        "images": ["ghcr.io/ahmed15-apt/agent-platform/worker:dev"],
        "conditions": [
            {"type": "Available", "status": "False", "reason": "MinimumReplicasUnavailable"},
            {"type": "Progressing", "status": "False", "reason": "ProgressDeadlineExceeded"},
        ],
        "resources": {"requests": {"cpu": "25m", "memory": "64Mi"}, "limits": {"cpu": "250m", "memory": "192Mi"}},
    }
}

# A tiny Prometheus instant-query result: the worker is not scraping, so `up`
# is 0 for exactly one target.
PROMETHEUS: dict[str, list[dict[str, Any]]] = {
    'up{namespace="agent-dev"}': [
        {"metric": {"job": "worker", "pod": "worker-5b7c9d4f6-hq2zt"}, "value": "0"},
        {"metric": {"job": "api", "pod": "api-7d9f6c8b4-w8klm"}, "value": "1"},
    ],
    "default": [{"metric": {}, "value": "0"}],
}
