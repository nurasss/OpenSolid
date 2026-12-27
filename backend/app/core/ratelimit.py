"""Sliding-window rate limiter returning 429 Problem JSON (API-03)."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict, deque

from app.core.errors import ProblemError


class SlidingWindowRateLimiter:
    def __init__(self, max_requests: int = 300, window_seconds: float = 60.0, max_buckets: int = 10_000) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.max_buckets = max_buckets
        # Least recently used first: when full, the key idle the longest is forgotten.
        self._buckets: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def check(self, key: str, trace_id: str) -> None:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            q = self._buckets.get(key)
            if q is None:
                q = self._buckets[key] = deque()
                if len(self._buckets) > self.max_buckets:
                    self._buckets.popitem(last=False)
            else:
                self._buckets.move_to_end(key)
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= self.max_requests:
                retry_after = max(1, int(self.window_seconds - (now - q[0])))
                raise ProblemError(
                    429,
                    "RATE_LIMITED",
                    "Too many requests",
                    f"Rate limit exceeded ({self.max_requests} req / {int(self.window_seconds)}s).",
                    f"Wait {retry_after} seconds and retry with backoff.",
                    trace_id=trace_id,
                    headers={"Retry-After": str(retry_after)},
                )
            q.append(now)

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


rate_limiter = SlidingWindowRateLimiter()
