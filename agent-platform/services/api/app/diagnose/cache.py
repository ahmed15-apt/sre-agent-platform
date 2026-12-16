"""Two small in-process helpers: a TTL cache and a per-minute rate limit.

Both are deliberately per-process, not per-cluster. With N replicas the effective
limits are N times the configured values, and the cache is not shared. That is
the right trade for this project: a shared cache would mean Redis, and the point
here is that the agent works with no extra infrastructure. The consequence is
documented in the README rather than hidden.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any


class TTLCache:
    """Key to value, with an expiry, and a size cap so a long uptime cannot leak."""

    def __init__(self, ttl_seconds: float, max_entries: int = 128) -> None:
        self.ttl_seconds = max(0.0, float(ttl_seconds))
        self.max_entries = max_entries
        self._items: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> Any | None:
        if self.ttl_seconds <= 0:
            return None
        now = time.monotonic()
        with self._lock:
            entry = self._items.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if expires_at <= now:
                self._items.pop(key, None)
                return None
            return value

    def put(self, key: str, value: Any) -> None:
        if self.ttl_seconds <= 0:
            return
        with self._lock:
            if len(self._items) >= self.max_entries:
                # Drop the soonest to expire: cheap, and good enough for 128 entries.
                oldest = min(self._items, key=lambda k: self._items[k][0])
                self._items.pop(oldest, None)
            self._items[key] = (time.monotonic() + self.ttl_seconds, value)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


@dataclass
class RateDecision:
    allowed: bool
    retry_after_seconds: int = 0


class RateLimiter:
    """A sliding window over the last 60 seconds.

    One shared budget for the whole process rather than per client: the thing
    being protected is the model quota and the API server, not one caller.
    """

    def __init__(self, per_minute: int) -> None:
        self.per_minute = max(0, int(per_minute))
        self._hits: deque[float] = deque()
        self._lock = threading.Lock()

    def check(self) -> RateDecision:
        if self.per_minute <= 0:
            return RateDecision(allowed=True)
        now = time.monotonic()
        window_start = now - 60.0
        with self._lock:
            while self._hits and self._hits[0] < window_start:
                self._hits.popleft()
            if len(self._hits) >= self.per_minute:
                retry_after = max(1, int(60.0 - (now - self._hits[0])))
                return RateDecision(allowed=False, retry_after_seconds=retry_after)
            self._hits.append(now)
            return RateDecision(allowed=True)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()
