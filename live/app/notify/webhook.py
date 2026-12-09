"""Signed customer webhooks.

A webhook delivery is a JSON ``POST`` with three headers:

``X-SMM-Event``
    The event name, e.g. ``order.completed``.
``X-SMM-Timestamp``
    Unix seconds at signing time.
``X-SMM-Signature``
    ``sha256=<hex HMAC-SHA256 of "timestamp.body">`` keyed with the webhook
    secret. The body is signed byte-for-byte as sent.

The destination is re-validated on every send — HTTPS only and a public IP
address — because DNS can be re-pointed at an internal host after the webhook
was created. Redirects are never followed.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

import httpx

from ..urlresolver import is_public_host
from ..util import dumps, utc_now
from .errors import DeliveryError, PermanentDeliveryError

#: Hard limit for one webhook POST.
WEBHOOK_TIMEOUT_SECONDS = 10.0
#: Ports accepted for a webhook destination (HTTPS default only).
_ALLOWED_PORTS = frozenset({443})

HostGuard = Callable[[str], bool]


def _host_guard(resolver: HostGuard | None) -> HostGuard:
    return resolver or is_public_host


def validate_webhook_url(url: str, *, resolver: HostGuard | None = None) -> str:
    """Validate a webhook destination and return its hostname.

    Raises :class:`PermanentDeliveryError` for anything that is not an HTTPS
    URL pointing at a public address.
    """
    candidate = (url or "").strip()
    if not candidate:
        raise PermanentDeliveryError("webhook url is empty")
    try:
        parts = urlsplit(candidate)
    except ValueError as exc:
        raise PermanentDeliveryError(f"invalid webhook url: {exc}") from exc
    if parts.scheme.lower() != "https":
        raise PermanentDeliveryError("webhook url must use https")
    if parts.username or parts.password:
        raise PermanentDeliveryError("webhook url must not contain credentials")
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise PermanentDeliveryError("webhook url has no host")
    try:
        port = parts.port
    except ValueError as exc:
        raise PermanentDeliveryError(f"invalid webhook port: {exc}") from exc
    if port is not None and port not in _ALLOWED_PORTS:
        raise PermanentDeliveryError("webhook url must use the https port")
    if not _host_guard(resolver)(host):
        raise PermanentDeliveryError(
            "webhook url must resolve to a public address"
        )
    return host


def compute_signature(secret: str, timestamp: str, body: str | bytes) -> str:
    """Hex HMAC-SHA256 over ``"timestamp.body"``."""
    payload = body.encode("utf-8") if isinstance(body, str) else body
    message = str(timestamp).encode("utf-8") + b"." + payload
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def signature_header(secret: str, timestamp: str, body: str | bytes) -> str:
    """Value for ``X-SMM-Signature`` (including the ``sha256=`` prefix)."""
    return f"sha256={compute_signature(secret, timestamp, body)}"


async def send(
    url: str,
    secret: str,
    event: str,
    payload: Mapping[str, Any],
    *,
    now: datetime | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    resolver: HostGuard | None = None,
    timeout: float = WEBHOOK_TIMEOUT_SECONDS,
) -> None:
    """Sign and POST one webhook. Raises :class:`DeliveryError` on failure."""
    validate_webhook_url(url, resolver=resolver)

    body = dumps(payload)
    timestamp = str(int((now or utc_now()).timestamp()))
    headers = {
        "Content-Type": "application/json",
        "X-SMM-Event": event,
        "X-SMM-Timestamp": timestamp,
        "X-SMM-Signature": signature_header(secret, timestamp, body),
    }
    try:
        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=False,
            transport=transport,
        ) as client:
            response = await client.post(url, content=body.encode("utf-8"), headers=headers)
    except httpx.HTTPError as exc:
        raise DeliveryError(f"webhook request failed: {exc}") from exc

    status = response.status_code
    if 200 <= status < 300:
        return
    if 300 <= status < 400:
        raise PermanentDeliveryError(
            f"webhook returned HTTP {status}; redirects are not followed"
        )
    if status == 429 or status >= 500:
        raise DeliveryError(f"webhook returned HTTP {status}")
    raise PermanentDeliveryError(f"webhook returned HTTP {status}")
