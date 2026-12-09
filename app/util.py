"""Small shared helpers: timestamps, JSON encoding, backoff maths."""

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from typing import Any


def utc_now() -> datetime:
    """Timezone-aware UTC clock (never use naive datetimes in this codebase)."""
    return datetime.now(timezone.utc)


def iso(value: datetime | None = None) -> str:
    """ISO-8601 string in UTC with millisecond precision.

    Milliseconds matter: retry timestamps are compared as strings in SQLite and
    sub-second backoff steps must remain distinguishable.
    """
    return (value or utc_now()).isoformat(timespec="milliseconds")


def parse_iso(text: str) -> datetime:
    """Inverse of :func:`iso`; tolerates a trailing ``Z``."""
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def dumps(payload: Any) -> str:
    """Stable JSON for log/event columns (handles enums and datetimes)."""
    return json.dumps(payload, default=str, ensure_ascii=False, sort_keys=True)


def compute_backoff(attempt: int, base: float, cap: float) -> float:
    """Exponential backoff with full jitter.

    ``attempt`` is 1-based: attempt 1 pays ~base, attempt 2 pays ~2*base, ...
    Jitter is applied *after* the cap so a herd of retries spreads out instead
    of synchronising on the cap value.
    """
    if attempt < 1:
        attempt = 1
    ceiling = min(cap, base * (2 ** (attempt - 1)))
    # Full jitter in [50%, 100%] of the ceiling: predictable growth, no thundering herd.
    return ceiling * random.uniform(0.5, 1.0)


def next_attempt_at(attempt: int, base: float, cap: float) -> str:
    """Timestamp string for the next retry, ready to store in SQLite."""
    return iso(utc_now() + timedelta(seconds=compute_backoff(attempt, base, cap)))


def cents_to_decimal(cents: int) -> str:
    """Render integer cents as a decimal string with exactly two places.

    Display only: money is stored and computed as integer cents everywhere else.
    A negative amount keeps its sign (``-5`` becomes ``"-0.05"``) without ever
    touching a float.
    """
    value = int(cents)
    sign = "-" if value < 0 else ""
    value = abs(value)
    return f"{sign}{value // 100}.{value % 100:02d}"
