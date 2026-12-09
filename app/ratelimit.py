"""Token-bucket rate limiting and client-IP resolution.

Each bucket holds ``per_min`` tokens and refills at ``per_min / 60`` tokens per
second, so a short burst is allowed and the long-run rate is exactly the
configured quota.

**In-memory, per process.** Restarting the API resets every bucket, and running
several API processes gives each process the full quota. That is fine for the
single-node panel this project targets; a multi-process or multi-host deployment
should move the buckets into Redis (or another shared store) behind the same
:meth:`RateLimiter.hit` call.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Callable

from fastapi import Request

#: Idle buckets are dropped once the dict grows past this size.
_PRUNE_THRESHOLD = 10_000
#: A bucket idle for longer than this is safe to forget (it has refilled anyway).
_PRUNE_AFTER_SECONDS = 3600.0


@dataclass(slots=True)
class _Bucket:
    tokens: float
    updated_at: float


class RateLimiter:
    """A dictionary of token buckets keyed by an arbitrary identity string."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._buckets: dict[str, _Bucket] = {}

    def hit(self, key: str, per_min: int) -> tuple[bool, int]:
        """Spend one token from ``key``'s bucket.

        Returns ``(allowed, retry_after_seconds)``; ``retry_after`` is ``0``
        when the request was allowed and otherwise the whole seconds until the
        next token becomes available (at least 1).
        """
        limit = max(1, int(per_min))
        rate = limit / 60.0
        now = self._clock()
        bucket = self._buckets.get(key)
        if bucket is None:
            self._prune(now)
            bucket = _Bucket(tokens=float(limit), updated_at=now)
            self._buckets[key] = bucket
        else:
            elapsed = max(0.0, now - bucket.updated_at)
            bucket.tokens = min(float(limit), bucket.tokens + elapsed * rate)
            bucket.updated_at = now
        if bucket.tokens >= 1.0:
            bucket.tokens -= 1.0
            return True, 0
        retry_after = max(1, math.ceil((1.0 - bucket.tokens) / rate))
        return False, retry_after

    def reset(self) -> None:
        """Forget every bucket (used by tests and on demand)."""
        self._buckets.clear()

    def _prune(self, now: float) -> None:
        if len(self._buckets) < _PRUNE_THRESHOLD:
            return
        for key, bucket in list(self._buckets.items()):
            if now - bucket.updated_at > _PRUNE_AFTER_SECONDS:
                self._buckets.pop(key, None)


def client_ip(request: Request, *, trust_proxy: bool | None = None) -> str:
    """The address a request is bucketed and audited under.

    ``X-Forwarded-For`` is honoured only when ``SMM_TRUST_PROXY_HEADERS`` is on,
    i.e. when the panel runs behind a reverse proxy you control. Otherwise a
    client could pick its own rate-limit bucket (and audit identity) by sending
    the header itself.
    """
    if trust_proxy is None:
        settings = getattr(request.app.state, "settings", None)
        trust_proxy = bool(getattr(settings, "trust_proxy_headers", False))
    if trust_proxy:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            first = forwarded.split(",")[0].strip()
            if first:
                return first
    client = request.client
    return client.host if client is not None else "unknown"
