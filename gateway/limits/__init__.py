"""Tenant and principal request limits with bounded in-flight writes.

Limits are keyed only on the authenticated (tenant_id, principal_id). The
in-memory backend is single-process; a shared backend must implement
`WindowBackend` and raise `LimiterUnavailable` when it cannot answer.
"""
from collections import defaultdict, deque
from contextlib import contextmanager
from typing import Iterator, Protocol
import logging
import threading
import time

from fastapi import HTTPException

from ..auth import Principal

log = logging.getLogger("gateway.limits")
WINDOW_SECONDS = 60.0


class LimiterUnavailable(Exception):
    """The shared limit store cannot decide; callers fail closed for writes."""


class WindowBackend(Protocol):
    def hit(self, key: str, limit: int, window: float) -> float | None:
        """Record one request; return seconds to wait if the limit is already reached."""

    def wait(self, key: str, limit: int, window: float) -> float | None:
        """Seconds to wait if the limit is already reached, recording nothing."""


class InMemoryWindow:
    """Sliding window per key; local single-process only."""
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._windows: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, window: float) -> float | None:
        now = self._clock()
        with self._lock:
            hits = self._windows[key]
            wait = self._wait(hits, limit, window, now)
            if wait is None:
                hits.append(now)
            return wait

    def wait(self, key: str, limit: int, window: float) -> float | None:
        with self._lock:
            hits = self._windows.get(key)
            return self._wait(hits, limit, window, self._clock()) if hits else None

    @staticmethod
    def _wait(hits: deque[float], limit: int, window: float, now: float) -> float | None:
        while hits and hits[0] <= now - window:
            hits.popleft()
        return window - (now - hits[0]) if len(hits) >= limit else None


def _rejected(status: int, code: str, message: str, retry_after: float) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": message},
                         headers={"Retry-After": str(max(1, int(retry_after) + 1))})


class RequestLimiter:
    def __init__(self, *, principal_per_minute: int, tenant_per_minute: int,
                 max_inflight_writes_per_tenant: int, backend: WindowBackend | None = None):
        if min(principal_per_minute, tenant_per_minute, max_inflight_writes_per_tenant) < 1:
            raise ValueError("Limits must be positive")
        self.principal_per_minute = principal_per_minute
        self.tenant_per_minute = tenant_per_minute
        self.max_inflight_writes = max_inflight_writes_per_tenant
        self.backend = backend or InMemoryWindow()
        self._inflight: dict[str, int] = defaultdict(int)
        self._inflight_lock = threading.Lock()

    def check(self, principal: Principal, *, write: bool) -> None:
        try:
            # The principal window is checked first so one noisy credential spends its own
            # budget before it can consume the tenant's.
            wait = self.backend.hit(f"p:{principal.tenant_id}:{principal.principal_id}",
                                    self.principal_per_minute, WINDOW_SECONDS)
            if wait is None:
                wait = self.backend.hit(f"t:{principal.tenant_id}", self.tenant_per_minute, WINDOW_SECONDS)
        except LimiterUnavailable:
            if write:
                log.warning("limiter unavailable; rejecting write", extra={"tenant_id": principal.tenant_id})
                raise _rejected(503, "limiter_unavailable",
                                "Writes are paused while request limits cannot be checked", 5)
            log.warning("limiter unavailable; allowing read", extra={"tenant_id": principal.tenant_id})
            return
        if wait is not None:
            raise _rejected(429, "rate_limited", "Request rate exceeded", wait)

    @contextmanager
    def write_slot(self, principal: Principal) -> Iterator[None]:
        tenant = principal.tenant_id
        with self._inflight_lock:
            if self._inflight[tenant] >= self.max_inflight_writes:
                raise _rejected(429, "write_concurrency_exceeded",
                                "Too many writes are in progress for this business", 1)
            self._inflight[tenant] += 1
        try:
            yield
        finally:
            with self._inflight_lock:
                self._inflight[tenant] -= 1

    def inflight_writes(self, tenant_id: str) -> int:
        with self._inflight_lock:
            return self._inflight[tenant_id]
