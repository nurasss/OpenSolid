"""Sliding-window rate limiter returning 429 Problem JSON (API-03)."""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

from app.core.errors import ProblemError


class SlidingWindowRateLimiter:
    def __init__(self, max_requests: int = 300, window_seconds: float = 60.0) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str, trace_id: str) -> None:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            q = self._buckets[key]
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
