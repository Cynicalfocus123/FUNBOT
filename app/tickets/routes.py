"""Support tickets: customer threads and the staff desk.

Customers talk to staff through ``/me/tickets`` and may only ever see their own
threads; another customer's ticket is reported as ``404``, never ``403``.
Staff work the same threads through ``/admin/tickets`` and can leave internal
notes, which never appear on a customer response.

Replies are ``multipart/form-data`` so they can carry up to
``SMM_TICKET_MAX_ATTACHMENTS`` files, each validated by real file signature in
:mod:`app.tickets.attachments`.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse

from ..audit import Actor, record as audit_record
from ..auth.deps import get_current_user, get_optional_user, require_admin_access
from ..config import Settings
from ..db import Database
from ..notify.outbox import notify_ticket_staff_reply
from ..models import (
    CannedResponseCreateRequest,
    CannedResponsePatchRequest,
    Role,
    TicketCategory,
    TicketCreateRequest,
    TicketPatchRequest,
    TicketPriority,
    TicketStatus,
    User,
)
from ..util import iso, utc_now
from .attachments import (
    StoredAttachment,
    remove_stored,
    resolve_path,
    store_uploads,
)

#: Statuses that still count as "open" for the per-customer quota.
_OPEN_STATUSES: tuple[str, ...] = (
    TicketStatus.OPEN.value,
    TicketStatus.PENDING_CUSTOMER.value,
    TicketStatus.PENDING_STAFF.value,
)
#: At most this many open tickets per customer.
MAX_OPEN_TICKETS = 5
#: An order in one of these states escalates a linked ticket to ``high``.
_FAILED_ORDER_STATUSES = ("failed", "dead_letter")

router = APIRouter(tags=["tickets"])
admin_router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    dependencies=[Depends(require_admin_access)],
)

_TICKET_SELECT = (
    "SELECT t.*, u.public_id AS user_public_id, u.username AS username,"
    " a.public_id AS assigned_public_id, a.username AS assigned_username,"
    " o.public_id AS order_public_id,"
    " (SELECT COUNT(*) FROM ticket_replies r WHERE r.ticket_id = t.id"
    "  AND r.internal_note = 0) AS reply_count,"
    " (SELECT MAX(r.created_at) FROM ticket_replies r WHERE r.ticket_id = t.id"
    "  AND r.internal_note = 0) AS last_reply_at"
    " FROM tickets t"
    " JOIN users u ON u.id = t.user_id"
    " LEFT JOIN users a ON a.id = t.assigned_to"
    " LEFT JOIN orders o ON o.id = t.order_id"
)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _actor(admin: User | None) -> User | Actor:
    return admin if admin is not None else Actor(None, "admin-key")


def _row_get(row: Mapping[str, Any], key: str, default: Any = None) -> Any:
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return default


def _ticket_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "public_id": row["public_id"],
        "subject": row["subject"],
        "category": row["category"],
        "priority": row["priority"],
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "first_response_at": row["first_response_at"],
        "resolved_at": row["resolved_at"],
        "order_public_id": _row_get(row, "order_public_id"),
        "user_public_id": _row_get(row, "user_public_id"),
        "username": _row_get(row, "username"),
        "assigned_to": _row_get(row, "assigned_public_id"),
        "assigned_to_username": _row_get(row, "assigned_username"),
        "reply_count": int(_row_get(row, "reply_count", 0) or 0),
        "last_reply_at": _row_get(row, "last_reply_at"),
    }


def _attachment_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    """Public view of an attachment: never leaks ``stored_name``."""
    return {
        "id": row["id"],
        "original_name": row["original_name"],
        "mime": row["mime"],
        "size_bytes": row["size_bytes"],
        "created_at": row["created_at"],
        "url": f"/tickets/attachments/{row['id']}",
    }


async def _ticket_row(
    db: Database, public_id: str, *, user_id: int | None = None
) -> Any:
    """One ticket row (with owner/assignee/order joins), or ``None``."""
    sql = f"{_TICKET_SELECT} WHERE t.public_id = ?"
    params: list[Any] = [public_id]
    if user_id is not None:
        sql += " AND t.user_id = ?"
        params.append(user_id)
    return await db.fetchone(sql, params)


async def _require_ticket(
    db: Database, public_id: str, *, user_id: int | None = None
) -> Any:
    row = await _ticket_row(db, public_id, user_id=user_id)
    if row is None:
        raise HTTPException(status_code=404, detail="ticket not found")
    return row


async def _reply_payloads(
    db: Database, ticket_id: int, *, include_internal: bool
) -> list[dict[str, Any]]:
    """Thread replies, newest last; internal notes only for staff callers."""
    sql = (
        "SELECT r.*, u.public_id AS author_public_id, u.username AS author_username,"
        " u.role AS author_role FROM ticket_replies r"
        " JOIN users u ON u.id = r.author_id WHERE r.ticket_id = ?"
    )
    if not include_internal:
        sql += " AND r.internal_note = 0"
    sql += " ORDER BY r.id"
    rows = await db.fetchall(sql, (ticket_id,))
    attachment_rows = await db.fetchall(
        "SELECT a.* FROM ticket_attachments a"
        " JOIN ticket_replies r ON r.id = a.reply_id"
        " WHERE r.ticket_id = ? ORDER BY a.id",
        (ticket_id,),
    )
    by_reply: dict[int, list[dict[str, Any]]] = {}
    for attachment in attachment_rows:
        by_reply.setdefault(int(attachment["reply_id"]), []).append(
            _attachment_payload(attachment)
        )
    payloads: list[dict[str, Any]] = []
    for row in rows:
        payloads.append(
            {
                "id": row["id"],
                "body": row["body"],
                "is_staff": bool(row["is_staff"]),
                "internal_note": bool(row["internal_note"]),
                "created_at": row["created_at"],
                "author": {
                    "public_id": row["author_public_id"],
                    "username": row["author_username"],
                    "role": row["author_role"],
                },
                "attachments": by_reply.get(int(row["id"]), []),
            }
        )
    return payloads


async def _ticket_detail(
    db: Database, row: Any, *, include_internal: bool
) -> dict[str, Any]:
    payload = _ticket_payload(row)
    payload["replies"] = await _reply_payloads(
        db, int(row["id"]), include_internal=include_internal
    )
    return payload


async def _audit_ticket(
    conn: Any,
    *,
    actor: Any,
    action: str,
    entity_id: str,
    before: Any = None,
    after: Any = None,
    ip: str | None = None,
) -> None:
    await audit_record(
        conn,
        actor=actor,
        action=action,
        entity_type="ticket",
        entity_id=entity_id,
        before=before,
        after=after,
        ip=ip,
    )


async def _insert_reply(
    conn: Any,
    *,
    ticket_id: int,
    author_id: int,
    is_staff: bool,
    body: str,
    internal_note: bool,
    stored: Sequence[StoredAttachment] = (),
) -> int:
    """Insert one reply and its attachments inside the caller's transaction."""
    now = iso()
    cursor = await conn.execute(
        "INSERT INTO ticket_replies (ticket_id, author_id, is_staff, body,"
        " internal_note, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (ticket_id, author_id, int(is_staff), body, int(internal_note), now),
    )
    reply_id = int(cursor.lastrowid or 0)
    for attachment in stored:
        await conn.execute(
            "INSERT INTO ticket_attachments (reply_id, stored_name, original_name,"
            " mime, size_bytes, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                reply_id,
                attachment.stored_name,
                attachment.original_name,
                attachment.mime,
                attachment.size_bytes,
                now,
            ),
        )
    return reply_id


def _auto_priority(
    category: TicketCategory,
    order_row: Any,
    requested: TicketPriority | None,
) -> str:
    """Staff-facing triage: payment issues and failed orders jump to ``high``."""
    if category is TicketCategory.PAYMENT:
        return TicketPriority.HIGH.value
    if order_row is not None and order_row["status"] in _FAILED_ORDER_STATUSES:
        return TicketPriority.HIGH.value
    return (requested or TicketPriority.NORMAL).value


# --------------------------------------------------------------------------- #
# Customer endpoints
# --------------------------------------------------------------------------- #
@router.post("/me/tickets", status_code=201)
async def create_ticket(
    payload: TicketCreateRequest,
    request: Request,
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Open a ticket. At most five may be open per customer (429 beyond that)."""
    db: Database = request.app.state.db

    order_row = None
    if payload.order_public_id:
        order_row = await db.fetchone(
            "SELECT id, public_id, status FROM orders WHERE public_id = ? AND user_id = ?",
            (payload.order_public_id, user.id),
        )
        if order_row is None:
            raise HTTPException(status_code=404, detail="order not found")

    priority = _auto_priority(payload.category, order_row, payload.priority)
    now = iso()
    public_id = uuid.uuid4().hex
    async with db.transaction() as conn:
        async with conn.execute(
            "SELECT COUNT(*) AS n FROM tickets WHERE user_id = ? AND status IN (?, ?, ?)",
            (user.id, *_OPEN_STATUSES),
        ) as cur:
            open_row = await cur.fetchone()
        if int(open_row["n"]) >= MAX_OPEN_TICKETS:
            raise HTTPException(
                status_code=429,
                detail=(
                    f"you already have {MAX_OPEN_TICKETS} open tickets; "
                    "close one before opening another"
                ),
            )
        cursor = await conn.execute(
            "INSERT INTO tickets (public_id, user_id, subject, category, priority,"
            " status, order_id, assigned_to, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)",
            (
                public_id,
                user.id,
                payload.subject,
                payload.category.value,
                priority,
                TicketStatus.OPEN.value,
                int(order_row["id"]) if order_row is not None else None,
                now,
                now,
            ),
        )
        ticket_id = int(cursor.lastrowid or 0)
        reply_id = await _insert_reply(
            conn,
            ticket_id=ticket_id,
            author_id=user.id,
            is_staff=False,
            body=payload.body,
            internal_note=False,
        )
        await _audit_ticket(
            conn,
            actor=user,
            action="ticket.create",
            entity_id=public_id,
            after={
                "subject": payload.subject,
                "category": payload.category.value,
                "priority": priority,
                "status": TicketStatus.OPEN.value,
                "order_public_id": payload.order_public_id,
                "reply_id": reply_id,
            },
            ip=_client_ip(request),
        )
    row = await _require_ticket(db, public_id, user_id=user.id)
    return await _ticket_detail(db, row, include_internal=False)


@router.get("/me/tickets")
async def list_my_tickets(
    request: Request,
    ticket_status: TicketStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(get_current_user),
) -> list[dict[str, Any]]:
    """The caller's own tickets, newest activity first."""
    clauses = ["t.user_id = ?"]
    params: list[Any] = [user.id]
    if ticket_status is not None:
        clauses.append("t.status = ?")
        params.append(ticket_status.value)
    params.extend([limit, offset])
    rows = await request.app.state.db.fetchall(
        "SELECT t.*, o.public_id AS order_public_id,"
        " (SELECT COUNT(*) FROM ticket_replies r WHERE r.ticket_id = t.id"
        "  AND r.internal_note = 0) AS reply_count,"
        " (SELECT MAX(r.created_at) FROM ticket_replies r WHERE r.ticket_id = t.id"
        "  AND r.internal_note = 0) AS last_reply_at"
        " FROM tickets t LEFT JOIN orders o ON o.id = t.order_id"
        f" WHERE {' AND '.join(clauses)}"
        " ORDER BY t.updated_at DESC, t.id DESC LIMIT ? OFFSET ?",
        params,
    )
    return [_ticket_payload(row) for row in rows]


@router.get("/me/tickets/{public_id}")
async def get_my_ticket(
    public_id: str,
    request: Request,
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """One of the caller's tickets, without any staff-internal notes."""
    db: Database = request.app.state.db
    row = await _require_ticket(db, public_id, user_id=user.id)
    return await _ticket_detail(db, row, include_internal=False)


@router.post("/me/tickets/{public_id}/reply")
async def reply_to_my_ticket(
    public_id: str,
    request: Request,
    body: str = Form(min_length=5, max_length=5000),
    files: list[UploadFile] | None = File(default=None),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Add a customer reply; the ticket goes back to ``pending_staff``."""
    db: Database = request.app.state.db
    settings: Settings = request.app.state.settings
    row = await _require_ticket(db, public_id, user_id=user.id)

    stored = await store_uploads(
        files,
        upload_dir=settings.ticket_upload_dir,
        max_files=settings.ticket_max_attachments,
        max_bytes=settings.ticket_max_attachment_bytes,
    )
    now = iso()
    try:
        async with db.transaction() as conn:
            reply_id = await _insert_reply(
                conn,
                ticket_id=int(row["id"]),
                author_id=user.id,
                is_staff=False,
                body=body,
                internal_note=False,
                stored=stored,
            )
            await conn.execute(
                "UPDATE tickets SET status = ?, updated_at = ? WHERE id = ?",
                (TicketStatus.PENDING_STAFF.value, now, int(row["id"])),
            )
            if row["status"] != TicketStatus.PENDING_STAFF.value:
                await _audit_ticket(
                    conn,
                    actor=user,
                    action="ticket.status",
                    entity_id=public_id,
                    before={"status": row["status"]},
                    after={"status": TicketStatus.PENDING_STAFF.value},
                    ip=_client_ip(request),
                )
            await _audit_ticket(
                conn,
                actor=user,
                action="ticket.reply",
                entity_id=public_id,
                after={
                    "reply_id": reply_id,
                    "internal_note": False,
                    "attachments": len(stored),
                },
                ip=_client_ip(request),
            )
    except BaseException:
        remove_stored(settings.ticket_upload_dir, stored)
        raise
    refreshed = await _require_ticket(db, public_id, user_id=user.id)
    return await _ticket_detail(db, refreshed, include_internal=False)


@router.post("/me/tickets/{public_id}/close")
async def close_my_ticket(
    public_id: str,
    request: Request,
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Close the caller's ticket; closing an already closed ticket is a no-op."""
    db: Database = request.app.state.db
    row = await _require_ticket(db, public_id, user_id=user.id)
    if row["status"] != TicketStatus.CLOSED.value:
        now = iso()
        async with db.transaction() as conn:
            cursor = await conn.execute(
                "UPDATE tickets SET status = ?, resolved_at = COALESCE(resolved_at, ?),"
                " updated_at = ? WHERE id = ? AND status != ?",
                (
                    TicketStatus.CLOSED.value,
                    now,
                    now,
                    int(row["id"]),
                    TicketStatus.CLOSED.value,
                ),
            )
            if (cursor.rowcount or 0) > 0:
                await _audit_ticket(
                    conn,
                    actor=user,
                    action="ticket.status",
                    entity_id=public_id,
                    before={"status": row["status"]},
                    after={"status": TicketStatus.CLOSED.value},
                    ip=_client_ip(request),
                )
    refreshed = await _require_ticket(db, public_id, user_id=user.id)
    return await _ticket_detail(db, refreshed, include_internal=False)


# --------------------------------------------------------------------------- #
# Attachment download (owner or admin only)
# --------------------------------------------------------------------------- #
@router.get("/tickets/attachments/{attachment_id}")
async def download_attachment(
    attachment_id: int,
    request: Request,
    x_admin_key: str | None = Header(default=None),
) -> FileResponse:
    """Download one attachment as a file; anyone else gets ``404``."""
    db: Database = request.app.state.db
    settings: Settings = request.app.state.settings
    row = await db.fetchone(
        "SELECT a.*, r.ticket_id AS ticket_id, t.user_id AS ticket_user_id"
        " FROM ticket_attachments a"
        " LEFT JOIN ticket_replies r ON r.id = a.reply_id"
        " LEFT JOIN tickets t ON t.id = r.ticket_id"
        " WHERE a.id = ?",
        (attachment_id,),
    )
    if row is None:
        raise HTTPException(status_code=404, detail="attachment not found")

    allowed = bool(settings.admin_api_key and x_admin_key == settings.admin_api_key)
    if not allowed:
        user = await get_optional_user(request)
        if user is None:
            raise HTTPException(status_code=401, detail="not authenticated")
        allowed = user.role is Role.ADMIN or (
            row["ticket_user_id"] is not None
            and int(row["ticket_user_id"]) == user.id
        )
    if not allowed:
        raise HTTPException(status_code=404, detail="attachment not found")

    path = resolve_path(settings.ticket_upload_dir, row["stored_name"])
    if not path.is_file():
        raise HTTPException(status_code=404, detail="attachment file is missing")
    # ``FileResponse`` sets ``Content-Disposition: attachment`` from ``filename``.
    return FileResponse(
        path,
        media_type=row["mime"],
        filename=Path(row["original_name"]).name,
    )


# --------------------------------------------------------------------------- #
# Staff endpoints
# --------------------------------------------------------------------------- #
@admin_router.get("/tickets")
async def list_tickets(
    request: Request,
    ticket_status: TicketStatus | None = Query(default=None, alias="status"),
    priority: TicketPriority | None = None,
    category: TicketCategory | None = None,
    assigned: str | None = None,
    search: str | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    admin: User | None = Depends(require_admin_access),
) -> list[dict[str, Any]]:
    """Staff queue: filter by state, triage, assignee and free text."""
    clauses: list[str] = []
    params: list[Any] = []
    if ticket_status is not None:
        clauses.append("t.status = ?")
        params.append(ticket_status.value)
    if priority is not None:
        clauses.append("t.priority = ?")
        params.append(priority.value)
    if category is not None:
        clauses.append("t.category = ?")
        params.append(category.value)
    term = (assigned or "").strip()
    if term:
        lowered = term.lower()
        if lowered == "me":
            if admin is None:
                raise HTTPException(
                    status_code=400,
                    detail="assigned=me requires an admin session (not X-Admin-Key)",
                )
            clauses.append("t.assigned_to = ?")
            params.append(admin.id)
        elif lowered in {"none", "unassigned"}:
            clauses.append("t.assigned_to IS NULL")
        else:
            clauses.append("(a.public_id = ? OR a.username = ?)")
            params.extend([term, term])
    text = (search or "").strip()
    if text:
        like = f"%{text}%"
        clauses.append(
            "(t.subject LIKE ? OR t.public_id LIKE ? OR u.username LIKE ?)"
        )
        params.extend([like, like, like])
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    params.extend([limit, offset])
    rows = await request.app.state.db.fetchall(
        "SELECT t.*, u.public_id AS user_public_id, u.username AS username,"
        " a.public_id AS assigned_public_id, a.username AS assigned_username,"
        " o.public_id AS order_public_id,"
        " (SELECT COUNT(*) FROM ticket_replies r WHERE r.ticket_id = t.id"
        "  AND r.internal_note = 0) AS reply_count,"
        " (SELECT MAX(r.created_at) FROM ticket_replies r WHERE r.ticket_id = t.id"
        "  AND r.internal_note = 0) AS last_reply_at"
        " FROM tickets t"
        " JOIN users u ON u.id = t.user_id"
        " LEFT JOIN users a ON a.id = t.assigned_to"
        " LEFT JOIN orders o ON o.id = t.order_id"
        f"{where} ORDER BY t.updated_at DESC, t.id DESC LIMIT ? OFFSET ?",
        params,
    )
    return [_ticket_payload(row) for row in rows]


@admin_router.get("/tickets/stats")
async def ticket_stats(request: Request) -> dict[str, Any]:
    """Open load by priority plus first-response/resolution averages."""
    db: Database = request.app.state.db
    rows = await db.fetchall(
        "SELECT priority, COUNT(*) AS n FROM tickets WHERE status IN (?, ?, ?)"
        " GROUP BY priority",
        _OPEN_STATUSES,
    )
    open_by_priority = {item.value: 0 for item in TicketPriority}
    for row in rows:
        open_by_priority[row["priority"]] = int(row["n"])

    async def average(column: str, days: int) -> dict[str, Any]:
        cutoff = iso(utc_now() - timedelta(days=days))
        # ``column`` is a literal chosen below, never user input.
        row = await db.fetchone(
            f"SELECT AVG((julianday({column}) - julianday(created_at)) * 86400.0)"
            f" AS avg_seconds, COUNT(*) AS n FROM tickets"
            f" WHERE {column} IS NOT NULL AND {column} >= ?",
            (cutoff,),
        )
        average_seconds = row["avg_seconds"]
        return {
            "avg_seconds": (
                round(float(average_seconds), 1)
                if average_seconds is not None
                else None
            ),
            "count": int(row["n"] or 0),
        }

    return {
        "open_by_priority": open_by_priority,
        "open_total": sum(open_by_priority.values()),
        "first_response": {
            "7d": await average("first_response_at", 7),
            "30d": await average("first_response_at", 30),
        },
        "resolution": {
            "7d": await average("resolved_at", 7),
            "30d": await average("resolved_at", 30),
        },
    }


@admin_router.get("/tickets/{public_id}")
async def get_ticket(
    public_id: str,
    request: Request,
    _admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Full thread for staff, including every internal note."""
    db: Database = request.app.state.db
    row = await _require_ticket(db, public_id)
    return await _ticket_detail(db, row, include_internal=True)


@admin_router.post("/tickets/{public_id}/reply")
async def reply_as_staff(
    public_id: str,
    request: Request,
    body: str | None = Form(default=None, max_length=5000),
    internal_note: bool = Form(default=False),
    canned_id: int | None = Form(default=None),
    files: list[UploadFile] | None = File(default=None),
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Post a staff reply (or an internal note) on a ticket."""
    db: Database = request.app.state.db
    settings: Settings = request.app.state.settings
    if admin is None:
        raise HTTPException(
            status_code=400,
            detail=(
                "staff replies need an admin session: X-Admin-Key carries no "
                "author identity"
            ),
        )
    row = await _require_ticket(db, public_id)

    canned_body = ""
    if canned_id is not None:
        canned = await db.fetchone(
            "SELECT * FROM canned_responses WHERE id = ?", (canned_id,)
        )
        if canned is None:
            raise HTTPException(status_code=404, detail="canned response not found")
        canned_body = canned["body"]
    resolved_body = (body or "").strip() or canned_body.strip()
    if not resolved_body:
        raise HTTPException(
            status_code=422, detail="a reply body or a canned_id is required"
        )

    stored = await store_uploads(
        files,
        upload_dir=settings.ticket_upload_dir,
        max_files=settings.ticket_max_attachments,
        max_bytes=settings.ticket_max_attachment_bytes,
    )
    now = iso()
    try:
        async with db.transaction() as conn:
            reply_id = await _insert_reply(
                conn,
                ticket_id=int(row["id"]),
                author_id=admin.id,
                is_staff=True,
                body=resolved_body,
                internal_note=internal_note,
                stored=stored,
            )
            if internal_note:
                await conn.execute(
                    "UPDATE tickets SET updated_at = ? WHERE id = ?",
                    (now, int(row["id"])),
                )
                new_status = row["status"]
            else:
                new_status = TicketStatus.PENDING_CUSTOMER.value
                await conn.execute(
                    "UPDATE tickets SET status = ?, updated_at = ?,"
                    " first_response_at = COALESCE(first_response_at, ?) WHERE id = ?",
                    (new_status, now, now, int(row["id"])),
                )
                if row["status"] != new_status:
                    await _audit_ticket(
                        conn,
                        actor=_actor(admin),
                        action="ticket.status",
                        entity_id=public_id,
                        before={"status": row["status"]},
                        after={"status": new_status},
                        ip=_client_ip(request),
                    )
            await _audit_ticket(
                conn,
                actor=_actor(admin),
                action="ticket.reply",
                entity_id=public_id,
                after={
                    "reply_id": reply_id,
                    "internal_note": bool(internal_note),
                    "canned_id": canned_id,
                    "attachments": len(stored),
                    "status": new_status,
                },
                ip=_client_ip(request),
            )
            if not internal_note:
                await notify_ticket_staff_reply(
                    conn,
                    ticket_public_id=public_id,
                    subject=row["subject"],
                    user_id=int(row["user_id"]),
                    reply_id=reply_id,
                )
    except BaseException:
        remove_stored(settings.ticket_upload_dir, stored)
        raise
    refreshed = await _require_ticket(db, public_id)
    return await _ticket_detail(db, refreshed, include_internal=True)


@admin_router.patch("/tickets/{public_id}")
async def update_ticket(
    public_id: str,
    payload: TicketPatchRequest,
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Change status, priority or assignment; every change is audited."""
    db: Database = request.app.state.db
    row = await _require_ticket(db, public_id)
    changes = payload.model_dump(exclude_unset=True)

    updates: dict[str, Any] = {}
    audited: list[tuple[str, dict[str, Any], dict[str, Any]]] = []

    if changes.get("status") is not None:
        new_status = changes["status"].value
        if new_status != row["status"]:
            updates["status"] = new_status
            if new_status in (TicketStatus.RESOLVED.value, TicketStatus.CLOSED.value):
                updates["resolved_at"] = row["resolved_at"] or iso()
            audited.append(
                ("ticket.status", {"status": row["status"]}, {"status": new_status})
            )

    if changes.get("priority") is not None:
        new_priority = changes["priority"].value
        if new_priority != row["priority"]:
            updates["priority"] = new_priority
            audited.append(
                (
                    "ticket.priority",
                    {"priority": row["priority"]},
                    {"priority": new_priority},
                )
            )

    if "assigned_to" in changes:
        raw = changes["assigned_to"]
        target_id: int | None = None
        target_public: str | None = None
        if raw is not None and str(raw).strip() and str(raw).strip().lower() != "unassigned":
            term = str(raw).strip()
            assigned = await db.fetchone(
                "SELECT id, public_id, role FROM users WHERE public_id = ? OR username = ?",
                (term, term),
            )
            if assigned is None:
                raise HTTPException(status_code=422, detail=f"unknown user {term}")
            if assigned["role"] != Role.ADMIN.value:
                raise HTTPException(
                    status_code=422, detail="tickets can only be assigned to an admin"
                )
            target_id = int(assigned["id"])
            target_public = assigned["public_id"]
        if target_id != row["assigned_to"]:
            updates["assigned_to"] = target_id
            audited.append(
                (
                    "ticket.assigned",
                    {"assigned_to": row["assigned_public_id"]},
                    {"assigned_to": target_public},
                )
            )

    if not updates:
        return await _ticket_detail(db, row, include_internal=True)

    now = iso()
    updates["updated_at"] = now
    assignments = ", ".join(f"{field} = ?" for field in updates)
    async with db.transaction() as conn:
        await conn.execute(
            f"UPDATE tickets SET {assignments} WHERE id = ?",
            (*updates.values(), int(row["id"])),
        )
        for action, before, after in audited:
            await _audit_ticket(
                conn,
                actor=_actor(admin),
                action=action,
                entity_id=public_id,
                before=before,
                after=after,
                ip=_client_ip(request),
            )
    refreshed = await _require_ticket(db, public_id)
    return await _ticket_detail(db, refreshed, include_internal=True)


# --------------------------------------------------------------------------- #
# Canned responses (no delete: disable instead)
# --------------------------------------------------------------------------- #
def _canned_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "body": row["body"],
        "enabled": bool(row["enabled"]),
        "created_by": _row_get(row, "created_by_username"),
        "created_at": row["created_at"],
    }


@admin_router.get("/canned-responses")
async def list_canned_responses(
    request: Request,
    enabled: bool | None = None,
) -> list[dict[str, Any]]:
    """Every canned response, optionally filtered by enabled state."""
    clauses: list[str] = []
    params: list[Any] = []
    if enabled is not None:
        clauses.append("c.enabled = ?")
        params.append(int(enabled))
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = await request.app.state.db.fetchall(
        "SELECT c.*, u.username AS created_by_username FROM canned_responses c"
        f" LEFT JOIN users u ON u.id = c.created_by{where} ORDER BY c.id",
        params,
    )
    return [_canned_payload(row) for row in rows]


@admin_router.post("/canned-responses", status_code=201)
async def create_canned_response(
    payload: CannedResponseCreateRequest,
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Create a reusable staff reply."""
    db: Database = request.app.state.db
    async with db.transaction() as conn:
        cursor = await conn.execute(
            "INSERT INTO canned_responses (title, body, enabled, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (
                payload.title,
                payload.body,
                int(payload.enabled),
                admin.id if admin is not None else None,
                iso(),
            ),
        )
        canned_id = int(cursor.lastrowid or 0)
        await audit_record(
            conn,
            actor=_actor(admin),
            action="canned_response.create",
            entity_type="canned_response",
            entity_id=canned_id,
            after={
                "title": payload.title,
                "enabled": payload.enabled,
            },
            ip=_client_ip(request),
        )
    row = await db.fetchone(
        "SELECT c.*, u.username AS created_by_username FROM canned_responses c"
        " LEFT JOIN users u ON u.id = c.created_by WHERE c.id = ?",
        (canned_id,),
    )
    return _canned_payload(row)


@admin_router.patch("/canned-responses/{canned_id}")
async def patch_canned_response(
    canned_id: int,
    payload: CannedResponsePatchRequest,
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Edit a canned response, or enable/disable it. There is no delete."""
    db: Database = request.app.state.db
    existing = await db.fetchone(
        "SELECT * FROM canned_responses WHERE id = ?", (canned_id,)
    )
    if existing is None:
        raise HTTPException(status_code=404, detail="canned response not found")
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        row = await db.fetchone(
            "SELECT c.*, u.username AS created_by_username FROM canned_responses c"
            " LEFT JOIN users u ON u.id = c.created_by WHERE c.id = ?",
            (canned_id,),
        )
        return _canned_payload(row)
    db_values: dict[str, Any] = {}
    for field, value in changes.items():
        if field == "enabled":
            db_values[field] = int(bool(value))
        elif value is not None:
            db_values[field] = value
    if not db_values:
        row = await db.fetchone(
            "SELECT c.*, u.username AS created_by_username FROM canned_responses c"
            " LEFT JOIN users u ON u.id = c.created_by WHERE c.id = ?",
            (canned_id,),
        )
        return _canned_payload(row)
    assignments = ", ".join(f"{field} = ?" for field in db_values)
    async with db.transaction() as conn:
        await conn.execute(
            f"UPDATE canned_responses SET {assignments} WHERE id = ?",
            (*db_values.values(), canned_id),
        )
        await audit_record(
            conn,
            actor=_actor(admin),
            action="canned_response.update",
            entity_type="canned_response",
            entity_id=canned_id,
            before={field: existing[field] for field in db_values},
            after=db_values,
            ip=_client_ip(request),
        )
    row = await db.fetchone(
        "SELECT c.*, u.username AS created_by_username FROM canned_responses c"
        " LEFT JOIN users u ON u.id = c.created_by WHERE c.id = ?",
        (canned_id,),
    )
    return _canned_payload(row)
