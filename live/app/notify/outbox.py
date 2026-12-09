"""The notification outbox.

Everything here runs **inside the caller's transaction** (``Database.transaction``
/ a ``conn`` handed in by an existing write path). The row that records "this
customer wants to know about X" therefore commits together with the change that
caused it, and rolls back with it if the change fails. Delivery happens later in
:mod:`app.notify.sender`.

Recipients are resolved here, not at delivery time:

* e-mail goes to the account's address, subject to ``user_notification_prefs``;
* webhooks are queued once per enabled subscription whose ``events`` list
  contains the event (an empty list means "all events");
* admin notifications are e-mailed to every active administrator.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any, Mapping

import aiosqlite

from ..config import Settings
from ..models import NotificationEvent
from ..util import dumps, iso, parse_iso, utc_now

#: Preference column that gates an email, when one exists.
_EMAIL_PREF: dict[str, str] = {
    NotificationEvent.ORDER_COMPLETED.value: "email_order_updates",
    NotificationEvent.ORDER_PARTIAL.value: "email_order_updates",
    NotificationEvent.ORDER_CANCELLED.value: "email_order_updates",
    NotificationEvent.ORDER_FAILED.value: "email_order_updates",
    NotificationEvent.TICKET_STAFF_REPLY.value: "email_ticket_replies",
    NotificationEvent.BALANCE_LOW.value: "email_low_balance",
}

_DEFAULT_PREFS = {
    "email_order_updates": 1,
    "email_ticket_replies": 1,
    "email_low_balance": 1,
}

#: balance.low is sent at most once per user in this window.
LOW_BALANCE_WINDOW = timedelta(hours=24)


def _payload(event: str, data: Mapping[str, Any]) -> dict[str, Any]:
    return {"event": event, **{key: value for key, value in data.items()}}


# --------------------------------------------------------------------------- #
# Low-level inserts (used by the write paths and by tests)
# --------------------------------------------------------------------------- #
async def enqueue_email(
    conn: aiosqlite.Connection,
    *,
    user_id: int | None,
    event: str,
    target: str,
    payload: Mapping[str, Any],
    now: datetime | None = None,
) -> int:
    """Insert one pending email row inside the caller's transaction."""
    moment = now or utc_now()
    cursor = await conn.execute(
        "INSERT INTO notification_outbox (channel, user_id, event, target,"
        " payload_json, status, attempts, next_attempt_at, created_at)"
        " VALUES ('email', ?, ?, ?, ?, 'pending', 0, ?, ?)",
        (user_id, event, target, dumps(_payload(event, payload)), iso(moment), iso(moment)),
    )
    return int(cursor.lastrowid or 0)


async def enqueue_webhook(
    conn: aiosqlite.Connection,
    *,
    user_id: int,
    event: str,
    webhook_id: int,
    payload: Mapping[str, Any],
    now: datetime | None = None,
) -> int:
    """Insert one pending webhook row (``target`` is the ``user_webhooks`` id)."""
    moment = now or utc_now()
    cursor = await conn.execute(
        "INSERT INTO notification_outbox (channel, user_id, event, target,"
        " payload_json, status, attempts, next_attempt_at, created_at)"
        " VALUES ('webhook', ?, ?, ?, ?, 'pending', 0, ?, ?)",
        (user_id, event, str(webhook_id), dumps(_payload(event, payload)), iso(moment), iso(moment)),
    )
    return int(cursor.lastrowid or 0)


# --------------------------------------------------------------------------- #
# Recipient resolution
# --------------------------------------------------------------------------- #
async def _prefs(conn: aiosqlite.Connection, user_id: int) -> dict[str, int]:
    async with conn.execute(
        "SELECT * FROM user_notification_prefs WHERE user_id = ?", (user_id,)
    ) as cur:
        row = await cur.fetchone()
    if row is None:
        return dict(_DEFAULT_PREFS)
    return {key: int(row[key]) for key in _DEFAULT_PREFS}


def _subscribed(events_text: str | None, event: str) -> bool:
    if events_text is None or not str(events_text).strip():
        return True
    names = {part.strip() for part in str(events_text).split(",") if part.strip()}
    return event in names


async def enqueue_for_user(
    conn: aiosqlite.Connection,
    *,
    user_id: int,
    event: str,
    payload: Mapping[str, Any],
    now: datetime | None = None,
) -> list[int]:
    """Queue one event for a user's e-mail and matching webhooks.

    Returns the ids of the rows inserted (empty when the user has opted out of
    the e-mail and has no matching webhook).
    """
    async with conn.execute(
        "SELECT email FROM users WHERE id = ?", (user_id,)
    ) as cur:
        user = await cur.fetchone()
    if user is None:
        return []

    inserted: list[int] = []
    pref = _EMAIL_PREF.get(event)
    prefs = await _prefs(conn, user_id)
    if pref is None or prefs.get(pref, 1):
        inserted.append(
            await enqueue_email(
                conn,
                user_id=user_id,
                event=event,
                target=user["email"],
                payload=_payload(event, payload),
                now=now,
            )
        )

    async with conn.execute(
        "SELECT id, events FROM user_webhooks WHERE user_id = ? AND enabled = 1"
        " ORDER BY id",
        (user_id,),
    ) as cur:
        hooks = await cur.fetchall()
    for hook in hooks:
        if _subscribed(hook["events"], event):
            inserted.append(
                await enqueue_webhook(
                    conn,
                    user_id=user_id,
                    event=event,
                    webhook_id=int(hook["id"]),
                    payload=_payload(event, payload),
                    now=now,
                )
            )
    return inserted


async def enqueue_admin_event(
    conn: aiosqlite.Connection,
    *,
    event: str,
    payload: Mapping[str, Any],
    now: datetime | None = None,
) -> list[int]:
    """Queue one event for every active administrator's e-mail address."""
    async with conn.execute(
        "SELECT id, email FROM users WHERE role = 'admin' AND status = 'active'"
        " ORDER BY id"
    ) as cur:
        admins = await cur.fetchall()
    inserted: list[int] = []
    for admin in admins:
        inserted.append(
            await enqueue_email(
                conn,
                user_id=int(admin["id"]),
                event=event,
                target=admin["email"],
                payload=_payload(event, payload),
                now=now,
            )
        )
    return inserted


# --------------------------------------------------------------------------- #
# Event helpers called by the business logic
# --------------------------------------------------------------------------- #
async def notify_order_event(
    conn: aiosqlite.Connection,
    order_id: int,
    event: str,
    *,
    now: datetime | None = None,
) -> list[int]:
    """Queue an order lifecycle event for the order's owner."""
    async with conn.execute(
        "SELECT id, public_id, user_id, status, service_code, quantity,"
        " delivered_quantity, charge_cents, refunded_cents FROM orders WHERE id = ?",
        (order_id,),
    ) as cur:
        row = await cur.fetchone()
    if row is None or row["user_id"] is None:
        return []
    return await enqueue_for_user(
        conn,
        user_id=int(row["user_id"]),
        event=event,
        payload={
            "order_id": row["public_id"],
            "status": row["status"],
            "service_code": row["service_code"],
            "quantity": int(row["quantity"]),
            "delivered_quantity": row["delivered_quantity"],
            "charge_cents": int(row["charge_cents"]),
            "refunded_cents": int(row["refunded_cents"]),
        },
        now=now,
    )


async def notify_ticket_staff_reply(
    conn: aiosqlite.Connection,
    *,
    ticket_public_id: str,
    subject: str,
    user_id: int,
    reply_id: int,
    now: datetime | None = None,
) -> list[int]:
    """Queue ``ticket.staff_reply`` for the ticket owner (never internal notes)."""
    return await enqueue_for_user(
        conn,
        user_id=user_id,
        event=NotificationEvent.TICKET_STAFF_REPLY.value,
        payload={
            "ticket_id": ticket_public_id,
            "ticket_subject": subject,
            "reply_id": reply_id,
        },
        now=now,
    )


async def notify_deposit(
    conn: aiosqlite.Connection,
    *,
    event: str,
    user_id: int,
    deposit_id: int,
    amount_cents: int,
    note: str | None = None,
    now: datetime | None = None,
) -> list[int]:
    """Queue ``deposit.approved`` / ``deposit.rejected`` for the depositor."""
    return await enqueue_for_user(
        conn,
        user_id=user_id,
        event=event,
        payload={
            "deposit_id": deposit_id,
            "amount_cents": int(amount_cents),
            "note": note,
        },
        now=now,
    )


async def _low_balance_recently_sent(
    conn: aiosqlite.Connection, user_id: int, moment: datetime
) -> bool:
    since = iso(moment - LOW_BALANCE_WINDOW)
    async with conn.execute(
        "SELECT 1 FROM notification_outbox WHERE event = ? AND user_id = ?"
        " AND created_at >= ? LIMIT 1",
        (NotificationEvent.BALANCE_LOW.value, user_id, since),
    ) as cur:
        return await cur.fetchone() is not None


async def maybe_balance_low(
    conn: aiosqlite.Connection,
    user_id: int,
    balance_cents: int,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> bool:
    """Queue ``balance.low`` when the wallet fell below ``SMM_LOW_BALANCE_CENTS``.

    Fires at most once per user per 24 hours. Returns ``True`` when queued.
    """
    threshold = int(settings.low_balance_cents)
    if threshold <= 0 or int(balance_cents) >= threshold:
        return False
    moment = now or utc_now()
    if await _low_balance_recently_sent(conn, user_id, moment):
        return False
    await enqueue_for_user(
        conn,
        user_id=user_id,
        event=NotificationEvent.BALANCE_LOW.value,
        payload={
            "balance_cents": int(balance_cents),
            "threshold_cents": threshold,
        },
        now=moment,
    )
    return True


async def _provider_low_recently_sent(
    conn: aiosqlite.Connection,
    provider_code: str,
    moment: datetime,
    window: timedelta = LOW_BALANCE_WINDOW,
) -> bool:
    since = iso(moment - window)
    async with conn.execute(
        "SELECT payload_json FROM notification_outbox WHERE event = ?"
        " AND created_at >= ?",
        (NotificationEvent.PROVIDER_LOW_BALANCE.value, since),
    ) as cur:
        rows = await cur.fetchall()
    for row in rows:
        try:
            payload = json.loads(row["payload_json"])
        except (TypeError, ValueError):
            continue
        if payload.get("provider_code") == provider_code:
            return True
    return False


async def maybe_provider_low_balance(
    conn: aiosqlite.Connection,
    provider_code: str,
    balance_cents: int,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> bool:
    """Queue ``provider.low_balance`` to the admins, at most once a day each."""
    threshold = int(settings.provider_low_balance_cents)
    if threshold <= 0 or int(balance_cents) >= threshold:
        return False
    moment = now or utc_now()
    if await _provider_low_recently_sent(conn, provider_code, moment):
        return False
    await enqueue_admin_event(
        conn,
        event=NotificationEvent.PROVIDER_LOW_BALANCE.value,
        payload={
            "provider_code": provider_code,
            "balance_cents": int(balance_cents),
            "threshold_cents": threshold,
        },
        now=moment,
    )
    return True


async def enqueue_order_stuck(
    conn: aiosqlite.Connection,
    *,
    order_public_id: str,
    hours_awaiting: float,
    status: str,
    now: datetime | None = None,
) -> list[int]:
    """Queue the admin ``order.stuck`` heads-up (task 13 watchdog)."""
    return await enqueue_admin_event(
        conn,
        event=NotificationEvent.ORDER_STUCK.value,
        payload={
            "order_id": order_public_id,
            "status": status,
            "hours_awaiting": round(float(hours_awaiting), 1),
        },
        now=now,
    )


def parse_timestamp(text: str) -> datetime:
    """Small re-export so tests and jobs share one timestamp parser."""
    return parse_iso(text)
