"""Test environment. These variables must be set before app.main is imported,
because settings are read once at import time."""

import os

os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("ADMIN_ENABLED", "true")
os.environ.setdefault("WORK_BASE_LATENCY_MS", "1")
os.environ.setdefault("WORK_ERROR_RATE", "0")
os.environ.setdefault("SHUTDOWN_GRACE_S", "0")
os.environ.setdefault("LOG_LEVEL", "WARNING")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


def metric_value(client: TestClient, name: str, **labels: str) -> float:
    """Sum the samples of one metric that match the given labels."""
    total = 0.0
    for line in client.get("/metrics").text.splitlines():
        if not line.startswith(name):
            continue
        if line.startswith("#"):
            continue
        head, _, value = line.rpartition(" ")
        matches = all(f'{key}="{val}"' in head for key, val in labels.items())
        if matches:
            total += float(value)
    return total
