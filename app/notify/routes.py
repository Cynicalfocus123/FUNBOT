"""Notification HTTP surface: customer preferences/webhooks and admin outbox.

Every customer route is scoped to the authenticated user. The admin routes sit
behind the same strict gate as the rest of ``/admin``.
"""

from __future__ import annotations

import json
import secrets
from typing import Any, Mapping

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from ..auth.deps import get_current_user, require_admin_access
from ..db import Database
from ..models import (
    NotificationPrefsUpdate,
    User,
    WebhookCreateRequest,
)
from ..util import iso
from .errors import PermanentDeliveryError
from .outbox import enqueue_webhook
from .webhook import validate_webhook_url

router = APIRouter(prefix="/me", tags=["notifications"])
admin_router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    dependencies=[Depends(require_admin_access)],
)

_DEFAULT_PREFS = {
    "email_order_updates": True,
    "email_ticket_replies": True,
    "email_low_balance": True,
}


def _event_list(events_text: str | None) -> list[str]:
    if not events_text:
        return []
    return [part.strip() for part in str(events_text).split(",") if part.strip()]


def _webhook_payload(row: Mapping[str, Any], *, secret: str | None = None) -> dict[str, Any]:
    """Webhook view. ``secret`` is only ever passed for the creation response."""
    payload: dict[str, Any] = {
        "id": row["id"],
        "url": row["url"],
        "events": _event_list(row["events"]),
        "enabled": bool(row["enabled"]),
        "created_at": row["created_at"],
        "secret_set": bool(row["secret"]),
    }
    if secret is not None:
        payload["secret"] = secret
    return payload


def _outbox_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    try:
        payload = json.loads(row["payload_json"])
    except (TypeError, ValueError):
        payload = {}
    return {
        "id": row["id"],
        "channel": row["channel"],
        "user_id": row["user_id"],
        "event": row["event"],
        "target": row["target"],
        "payload": payload,
        "status": row["status"],
        "attempts": row["attempts"],
        "next_attempt_at": row["next_attempt_at"],
        "last_error": row["last_error"],
        "created_at": row["created_at"],
        "sent_at": row["sent_at"],
    }


async def _load_prefs(db: Database, user_id: int) -> dict[str, bool]:
    row = await db.fetchone(
        "SELECT * FROM user_notification_prefs WHERE user_id = ?", (user_id,)
    )
    if row is None:
        return dict(_DEFAULT_PREFS)
    return {key: bool(row[key]) for key in _DEFAULT_PREFS}


async def _own_webhook(db: Database, user_id: int, webhook_id: int) -> Any:
    row = await db.fetchone(
        "SELECT * FROM user_webhooks WHERE id = ? AND user_id = ?",
        (webhook_id, user_id),
    )
    if row is None:
        raise HTTPException(status_code=404, detail="webhook not found")
    return row


# --------------------------------------------------------------------------- #
# Preferences
# --------------------------------------------------------------------------- #
@router.get("/notification-prefs")
async def get_notification_prefs(
    request: Request, user: User = Depends(get_current_user)
) -> dict[str, bool]:
    """The caller's e-mail preferences (defaults are all enabled)."""
    return await _load_prefs(request.app.state.db, user.id)


@router.put("/notification-prefs")
async def update_notification_prefs(
    payload: NotificationPrefsUpdate,
    request: Request,
    user: User = Depends(get_current_user),
) -> dict[str, bool]:
    """Update one or more preferences; omitted flags are left unchanged."""
    db: Database = request.app.state.db
    changes = payload.model_dump(exclude_unset=True)
    current = await _load_prefs(db, user.id)
    for key, value in changes.items():
        if value is not None:
            current[key] = bool(value)
    async with db.transaction() as conn:
        await conn.execute(
            "INSERT INTO user_notification_prefs (user_id, email_order_updates,"
            " email_ticket_replies, email_low_balance) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(user_id) DO UPDATE SET"
            " email_order_updates = excluded.email_order_updates,"
            " email_ticket_replies = excluded.email_ticket_replies,"
            " email_low_balance = excluded.email_low_balance",
            (
                user.id,
                int(current["email_order_updates"]),
                int(current["email_ticket_replies"]),
                int(current["email_low_balance"]),
            ),
        )
    return current


# --------------------------------------------------------------------------- #
# Webhooks
# --------------------------------------------------------------------------- #
@router.post("/webhooks", status_code=201)
async def create_webhook(
    payload: WebhookCreateRequest,
    request: Request,
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Register a webhook. The signing secret is shown exactly once, here."""
    db: Database = request.app.state.db
    try:
        validate_webhook_url(payload.url)
    except PermanentDeliveryError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    secret = secrets.token_urlsafe(32)
    async with db.transaction() as conn:
        cursor = await conn.execute(
            "INSERT INTO user_webhooks (user_id, url, secret, events, enabled, created_at)"
            " VALUES (?, ?, ?, ?, 1, ?)",
            (user.id, payload.url, secret, ",".join(payload.events), iso()),
        )
        webhook_id = int(cursor.lastrowid or 0)
    row = await db.fetchone("SELECT * FROM user_webhooks WHERE id = ?", (webhook_id,))
    return _webhook_payload(row, secret=secret)


@router.get("/webhooks")
async def list_webhooks(
    request: Request, user: User = Depends(get_current_user)
) -> list[dict[str, Any]]:
    """The caller's webhooks; secrets are never returned again."""
    rows = await request.app.state.db.fetchall(
        "SELECT * FROM user_webhooks WHERE user_id = ? ORDER BY id", (user.id,)
    )
    return [_webhook_payload(row) for row in rows]


@router.post("/webhooks/{webhook_id}/disable")
async def disable_webhook(
    webhook_id: int, request: Request, user: User = Depends(get_current_user)
) -> dict[str, Any]:
    """Stop delivering a webhook. There is no delete, so history stays intact."""
    db: Database = request.app.state.db
    await _own_webhook(db, user.id, webhook_id)
    async with db.transaction() as conn:
        await conn.execute(
            "UPDATE user_webhooks SET enabled = 0 WHERE id = ? AND user_id = ?",
            (webhook_id, user.id),
        )
    row = await db.fetchone("SELECT * FROM user_webhooks WHERE id = ?", (webhook_id,))
    return _webhook_payload(row)


@router.post("/webhooks/{webhook_id}/test")
async def test_webhook(
    webhook_id: int, request: Request, user: User = Depends(get_current_user)
) -> dict[str, Any]:
    """Queue a test event for one webhook (delivered by the sender loop)."""
    db: Database = request.app.state.db
    row = await _own_webhook(db, user.id, webhook_id)
    if not bool(row["enabled"]):
        raise HTTPException(status_code=409, detail="webhook is disabled")
    async with db.transaction() as conn:
        notification_id = await enqueue_webhook(
            conn,
            user_id=user.id,
            event="webhook.test",
            webhook_id=webhook_id,
            payload={"message": "This is a test notification from the panel."},
        )
    return {"queued": True, "notification_id": notification_id, "event": "webhook.test"}


# --------------------------------------------------------------------------- #
# Admin outbox
# --------------------------------------------------------------------------- #
@admin_router.get("/notifications")
async def list_notifications(
    request: Request,
    notification_status: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[dict[str, Any]]:
    """Newest-first outbox rows, optionally filtered by status."""
    clauses: list[str] = []
    params: list[Any] = []
    if notification_status is not None:
        clauses.append("status = ?")
        params.append(notification_status)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    params.extend([limit, offset])
    rows = await request.app.state.db.fetchall(
        f"SELECT * FROM notification_outbox{where} ORDER BY id DESC LIMIT ? OFFSET ?",
        params,
    )
    return [_outbox_payload(row) for row in rows]


@admin_router.post("/notifications/{notification_id}/retry")
async def retry_notification(
    notification_id: int, request: Request
) -> dict[str, Any]:
    """Put one outbox row back on the queue with a clean attempt counter."""
    db: Database = request.app.state.db
    row = await db.fetchone(
        "SELECT * FROM notification_outbox WHERE id = ?", (notification_id,)
    )
    if row is None:
        raise HTTPException(status_code=404, detail="notification not found")
    async with db.transaction() as conn:
        await conn.execute(
            "UPDATE notification_outbox SET status = 'pending', attempts = 0,"
            " next_attempt_at = ?, last_error = NULL, sent_at = NULL WHERE id = ?",
            (iso(), notification_id),
        )
    refreshed = await db.fetchone(
        "SELECT * FROM notification_outbox WHERE id = ?", (notification_id,)
    )
    return _outbox_payload(refreshed)
