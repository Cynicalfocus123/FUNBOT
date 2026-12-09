"""Failed-login throttling.

State lives in memory **in this process only**: restarting the API resets the
counters and multiple API processes do not share them. That is acceptable for a
single-node panel; a multi-node deployment would move this state to the
database or a shared cache.
"""

from __future__ import annotations

import math
import time
from typing import Callable

_FAILURE_LIMIT = 5
_WINDOW_SECONDS = 15 * 60


class LoginThrottle:
    """Track failed logins per identity with a sliding window."""

    def __init__(
        self,
        *,
        limit: int = _FAILURE_LIMIT,
        window_seconds: float = _WINDOW_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if limit < 1:
            raise ValueError("limit must be positive")
        self.limit = limit
        self.window_seconds = float(window_seconds)
        self._clock = clock
        self._failures: dict[str, list[float]] = {}

    def _recent(self, identity: str) -> list[float]:
        cutoff = self._clock() - self.window_seconds
        recent = [stamp for stamp in self._failures.get(identity, ()) if stamp > cutoff]
        if recent:
            self._failures[identity] = recent
        else:
            self._failures.pop(identity, None)
        return recent

    def retry_after(self, identity: str) -> int | None:
        """Seconds to wait, or ``None`` when the identity is not blocked."""
        recent = self._recent(identity)
        if len(recent) < self.limit:
            return None
        wait = self.window_seconds - (self._clock() - recent[0])
        return max(1, math.ceil(wait))

    def record_failure(self, identity: str) -> None:
        recent = self._recent(identity)
        recent.append(self._clock())
        self._failures[identity] = recent

    def reset(self, identity: str) -> None:
        self._failures.pop(identity, None)
