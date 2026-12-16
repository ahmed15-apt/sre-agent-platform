"""Structured JSON logging.

One JSON object per line on stdout. That is the contract the logging stack
relies on: Grafana Alloy parses these fields (see
agent-gitops/logging/alloy/config.alloy) and Loki indexes level and route as
labels. Never log to a file: the container runtime collects stdout.
"""

from __future__ import annotations

import contextvars
import json
import logging
import sys
from datetime import datetime, timezone
from typing import Any

# Filled by the request middleware, read by the formatter. A contextvar keeps
# it correct across concurrent requests.
request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": _utc_now(),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        extra = getattr(record, "fields", None)
        if isinstance(extra, dict):
            payload.update(extra)
        request_id = request_id_var.get()
        if request_id:
            payload.setdefault("request_id", request_id)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, separators=(",", ":"), default=str)


def setup_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level.upper())
    # uvicorn installs its own handlers; drop them so every line stays JSON.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True


def log_event(logger: logging.Logger, event: str, level: int = logging.INFO, **fields: Any) -> None:
    """Emit one structured event. `event` is a stable, low-cardinality name."""
    logger.log(level, event, extra={"fields": {"event": event, **fields}})
