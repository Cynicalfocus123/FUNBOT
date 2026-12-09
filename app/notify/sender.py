"""Notification sender: claims due outbox rows and delivers them.

``run_once`` is the unit of work the scheduler calls every 30 seconds (task 13)
and the tests call directly. A row is claimed by pushing its
``next_attempt_at`` forward inside one ``BEGIN IMMEDIATE`` transaction, so two
senders can never deliver the same row at the same time.

Failed delivery follows a fixed schedule of 1, 5, 30, 120 and 600 minutes. A
fifth failure (``MAX_ATTEMPTS`` attempts in total) parks the row as ``failed``
instead of scheduling a sixth try. A permanent failure — SMTP not configured, a
webhook that was deleted/disabled, a destination that resolves to a private
address — is marked ``failed`` immediately because retrying cannot fix it.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Any, Callable

import aiosqlite

from ..config import Settings
from ..db import Database
from ..util import iso, utc_now
from . import email as email_module
from . import webhook as webhook_module
from .errors import PermanentDeliveryError

log = logging.getLogger("panel.notify")

#: Backoff after the Nth failed attempt, in minutes.
RETRY_DELAYS_MINUTES: tuple[int, ...] = (1, 5, 30, 120, 600)
#: Attempts before a row is parked as ``failed``.
MAX_ATTEMPTS = 5
#: How long a claimed row is invisible to another sender.
CLAIM_LEASE = timedelta(minutes=10)

EmailSender = Callable[[Settings, str, str, dict[str, Any]], Any]
WebhookSender = Callable[[str, str, str, dict[str, Any]], Any]


def retry_delay_minutes(attempts: int) -> int:
    """Backoff for the ``attempts``-th failed attempt (1-based)."""
    if attempts < 1:
        attempts = 1
    index = min(attempts, len(RETRY_DELAYS_MINUTES)) - 1
    return RETRY_DELAYS_MINUTES[index]


def _load_payload(raw: str) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


async def _claim(
    db: Database, moment: datetime, limit: int
) -> list[aiosqlite.Row]:
    due = iso(moment)
    lease = iso(moment + CLAIM_LEASE)
    async with db.transaction() as conn:
        rows = await conn.execute_fetchall(
            "SELECT * FROM notification_outbox"
            " WHERE status = 'pending'"
            " AND (next_attempt_at IS NULL OR next_attempt_at <= ?)"
            " ORDER BY id LIMIT ?",
            (due, max(1, int(limit))),
        )
        if not rows:
            return []
        ids = [int(row["id"]) for row in rows]
        placeholders = ",".join("?" for _ in ids)
        await conn.execute(
            f"UPDATE notification_outbox SET next_attempt_at = ?"
            f" WHERE id IN ({placeholders})",
            (lease, *ids),
        )
    return list(rows)


async def _mark_sent(db: Database, row_id: int, moment: datetime) -> None:
    async with db.transaction() as conn:
        await conn.execute(
            "UPDATE notification_outbox SET status = 'sent', attempts = attempts + 1,"
            " next_attempt_at = NULL, last_error = NULL, sent_at = ?"
            " WHERE id = ? AND status = 'pending'",
            (iso(moment), row_id),
        )


async def _mark_failed(
    db: Database,
    row_id: int,
    attempts: int,
    error: str,
    moment: datetime,
    *,
    permanent: bool,
) -> str:
    """Record one failed attempt; returns the new status."""
    error_text = error[:1000]
    if permanent or attempts >= MAX_ATTEMPTS:
        async with db.transaction() as conn:
            await conn.execute(
                "UPDATE notification_outbox SET status = 'failed', attempts = ?,"
                " next_attempt_at = NULL, last_error = ?"
                " WHERE id = ? AND status = 'pending'",
                (attempts, error_text, row_id),
            )
        return "failed"
    next_attempt = iso(moment + timedelta(minutes=retry_delay_minutes(attempts)))
    async with db.transaction() as conn:
        await conn.execute(
            "UPDATE notification_outbox SET status = 'pending', attempts = ?,"
            " next_attempt_at = ?, last_error = ?"
            " WHERE id = ? AND status = 'pending'",
            (attempts, next_attempt, error_text, row_id),
        )
    return "pending"


async def _deliver_webhook(
    db: Database,
    row: aiosqlite.Row,
    payload: dict[str, Any],
    webhook_sender: WebhookSender,
    moment: datetime,
) -> None:
    try:
        webhook_id = int(str(row["target"]))
    except (TypeError, ValueError) as exc:
        raise PermanentDeliveryError("webhook target is not a valid id") from exc
    hook = await db.fetchone(
        "SELECT id, url, secret, enabled FROM user_webhooks WHERE id = ?",
        (webhook_id,),
    )
    if hook is None:
        raise PermanentDeliveryError("webhook no longer exists")
    if not bool(hook["enabled"]):
        raise PermanentDeliveryError("webhook is disabled")
    await webhook_sender(
        str(hook["url"]), str(hook["secret"]), str(row["event"]), payload
    )


async def run_once(
    limit: int = 50,
    *,
    db: Database,
    settings: Settings,
    now: datetime | None = None,
    email_sender: EmailSender | None = None,
    webhook_sender: WebhookSender | None = None,
) -> dict[str, int]:
    """Claim up to ``limit`` due rows and deliver them.

    Returns ``{"processed", "sent", "retried", "failed"}``. Real SMTP/HTTP
    senders are used unless a fake is injected (tests do that).
    """
    moment = now or utc_now()
    email_sender = email_sender or _default_email_sender
    webhook_sender = webhook_sender or _default_webhook_sender

    rows = await _claim(db, moment, limit)
    summary = {"processed": 0, "sent": 0, "retried": 0, "failed": 0}
    for row in rows:
        summary["processed"] += 1
        payload = _load_payload(row["payload_json"])
        attempts = int(row["attempts"]) + 1
        try:
            if row["channel"] == "email":
                await email_sender(settings, str(row["target"]), str(row["event"]), payload)
            elif row["channel"] == "webhook":
                await _deliver_webhook(db, row, payload, webhook_sender, moment)
            else:
                raise PermanentDeliveryError(f"unknown channel: {row['channel']}")
        except PermanentDeliveryError as exc:
            await _mark_failed(
                db, int(row["id"]), attempts, str(exc), moment, permanent=True
            )
            summary["failed"] += 1
        except Exception as exc:  # noqa: BLE001 - one row must not stop the batch
            status = await _mark_failed(
                db, int(row["id"]), attempts, str(exc), moment, permanent=False
            )
            summary["retried" if status == "pending" else "failed"] += 1
        else:
            await _mark_sent(db, int(row["id"]), moment)
            summary["sent"] += 1
    return summary


async def _default_email_sender(
    settings: Settings, recipient: str, event: str, payload: dict[str, Any]
) -> None:
    await email_module.send(settings, recipient, event, payload)


async def _default_webhook_sender(
    url: str, secret: str, event: str, payload: dict[str, Any]
) -> None:
    await webhook_module.send(url, secret, event, payload)
