"""Admin-only HTTP routes.

Every route in this router requires either a logged-in admin session or the
legacy ``X-Admin-Key`` header (see :func:`app.auth.deps.require_admin_access`).
Every mutating route writes an ``audit_log`` row in the same transaction as the
change it describes.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Literal, Mapping

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from ..audit import Actor, record as audit_record
from ..auth.deps import require_admin_access
from ..models import (
    BalanceAdjustRequest,
    NotificationEvent,
    BanUserRequest,
    BulkServiceRequest,
    CategoryCreateRequest,
    CategoryPatchRequest,
    NoteRequest,
    OrderPartialRequest,
    OrderStatus,
    PaymentMethodCreateRequest,
    PaymentMethodKind,
    PaymentMethodPatchRequest,
    PriceRuleCreateRequest,
    PriceRulePatchRequest,
    Role,
    RoleUpdateRequest,
    ServiceCreateRequest,
    ServicePatchRequest,
    User,
    UserStatus,
    WalletKind,
    WalletTransactionView,
)
from ..notify.outbox import maybe_balance_low, notify_deposit
from ..provider_sync import check_balance, poll_open_orders, sync_services
from ..providers.base import ProviderError
from ..providers.registry import UnknownProvider
from ..util import iso
from ..wallet import InsufficientFunds, apply as wallet_apply, ceil_div

router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    dependencies=[Depends(require_admin_access)],
)


@router.get("/audit")
async def list_audit(
    request: Request,
    entity_type: str | None = None,
    entity_id: str | None = None,
    actor: str | None = None,
    action: str | None = None,
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = Query(default=None, alias="to"),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[dict[str, Any]]:
    """Newest-first audit trail, optionally filtered."""
    clauses: list[str] = []
    params: list[Any] = []
    if entity_type:
        clauses.append("entity_type = ?")
        params.append(entity_type)
    if entity_id:
        clauses.append("entity_id = ?")
        params.append(entity_id)
    if actor:
        clauses.append("actor_label = ?")
        params.append(actor)
    if action:
        clauses.append("action = ?")
        params.append(action)
    if from_:
        clauses.append("at >= ?")
        params.append(from_)
    if to:
        clauses.append("at <= ?")
        params.append(to)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    params.extend([limit, offset])
    rows = await request.app.state.db.fetchall(
        f"SELECT * FROM audit_log{where} ORDER BY at DESC, id DESC LIMIT ? OFFSET ?",
        params,
    )
    return [dict(row) for row in rows]


# --------------------------------------------------------------------------- #
# Provider accounts
# --------------------------------------------------------------------------- #
async def _provider_adapter(request: Request, code: str):
    row = await request.app.state.db.get_provider(code)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown provider")
    try:
        adapter = request.app.state.registry.get(code)
    except UnknownProvider as exc:
        raise HTTPException(
            status_code=409, detail="provider is not configured or not registered"
        ) from exc
    return row, adapter


@router.get("/providers")
async def list_providers(request: Request) -> list[dict[str, Any]]:
    rows = await request.app.state.db.list_providers()
    return [dict(row) for row in rows]


@router.post("/providers/{code}/sync-services")
async def sync_provider_services(code: str, request: Request) -> dict[str, Any]:
    _row, adapter = await _provider_adapter(request, code)
    try:
        summary = await sync_services(
            request.app.state.db,
            code,
            adapter,
            settings=request.app.state.settings,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown provider") from exc
    except ProviderError as exc:
        raise HTTPException(
            status_code=502, detail=f"provider sync failed: {exc}"
        ) from exc
    return {"provider_code": code, **summary}


@router.post("/providers/{code}/check-balance")
async def check_provider_balance(code: str, request: Request) -> dict[str, Any]:
    _row, adapter = await _provider_adapter(request, code)
    try:
        balance_cents = await check_balance(
            request.app.state.db,
            code,
            adapter,
            settings=request.app.state.settings,
        )
    except ProviderError as exc:
        raise HTTPException(
            status_code=502, detail=f"provider balance check failed: {exc}"
        ) from exc
    return {"provider_code": code, "balance_cents": balance_cents}


@router.post("/providers/poll-now")
async def poll_providers_now(request: Request) -> dict[str, int]:
    updated = await poll_open_orders(
        request.app.state.db,
        request.app.state.queue,
        request.app.state.registry,
    )
    return {"updated": updated}


# --------------------------------------------------------------------------- #
# Shared helpers
# --------------------------------------------------------------------------- #
def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _actor(admin: User | None) -> User | Actor:
    """Audit actor for an admin call: the session user, else the legacy key."""
    return admin if admin is not None else Actor(None, "admin-key")


def _actor_label(admin: User | None) -> str:
    return admin.username if admin is not None else "admin-key"


def _actor_id(admin: User | None) -> int | None:
    """``created_by`` for the wallet journal (``None`` for key-only access)."""
    return admin.id if admin is not None else None


def _row_get(row: Mapping[str, Any], key: str, default: Any = None) -> Any:
    """Read an optional column from a row/dict without raising."""
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return default


def _as_int(row: Mapping[str, Any], key: str, default: int = 0) -> int:
    value = _row_get(row, key, default)
    return int(value) if value is not None else default


#: Every free-text admin filter is capped at this many characters.
MAX_SEARCH_CHARS = 100


def _clean_term(value: str | None) -> str:
    """Trim a search value and cap its length (SQL injection is impossible:
    every value below is a bound parameter)."""
    return (value or "").strip()[:MAX_SEARCH_CHARS]


def _escape_like(term: str) -> str:
    """Escape ``%``, ``_`` and ``\\`` for a SQLite ``LIKE ... ESCAPE '\\'``."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _like(term: str, *, prefix: bool = False) -> str:
    escaped = _escape_like(term)
    return escaped + "%" if prefix else "%" + escaped + "%"


def _order_id_query(term: str) -> str:
    """``#abc123`` and ``abc123`` both mean the same order id."""
    return term[1:] if term.startswith("#") else term


def _strip_id_prefix(term: str, prefix: str) -> str:
    if term[: len(prefix)].upper() == prefix.upper():
        return term[len(prefix):]
    return term


def _payment_id_query(term: str) -> str:
    """``F-10001`` and ``10001`` both mean the same payment id."""
    return _strip_id_prefix(term, "F-")


def _wallet_id_query(term: str) -> str:
    """``T-42`` and ``42`` both mean the same wallet transaction id."""
    return _strip_id_prefix(term, "T-")


def _numeric_id_query(term: str, prefix: str) -> str | None:
    """The digits when ``term`` is ``42`` or ``<prefix>42``, else ``None``.

    Used to rank an exact id match above rows that merely contain the same
    digits in a username, email or note.
    """
    candidate = _strip_id_prefix(term, prefix)
    return candidate if candidate.isdigit() else None


def _user_filter_clause(alias: str = "u") -> str:
    """Case-insensitive partial match on username, email or public id."""
    return (
        f"({alias}.username LIKE ? ESCAPE '\\'"
        f" OR {alias}.email LIKE ? ESCAPE '\\'"
        f" OR {alias}.public_id LIKE ? ESCAPE '\\')"
    )


def _user_filter_params(term: str) -> list[str]:
    pattern = _like(term)
    return [pattern, pattern, pattern]


async def _require_user(request: Request, public_id: str) -> Any:
    row = await request.app.state.db.fetchone(
        "SELECT * FROM users WHERE public_id = ?", (public_id,)
    )
    if row is None:
        raise HTTPException(status_code=404, detail="user not found")
    return row


def _user_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    """Admin view of a user account (never includes ``password_hash``)."""
    charged = _as_int(row, "charged_cents")
    refunded = _as_int(row, "refunded_cents")
    return {
        "public_id": row["public_id"],
        "username": row["username"],
        "email": row["email"],
        "role": row["role"],
        "status": row["status"],
        "balance_cents": int(row["balance_cents"]),
        "total_spent_cents": charged - refunded,
        "total_charged_cents": charged,
        "total_refunded_cents": refunded,
        "order_count": _as_int(row, "order_count"),
        "created_at": row["created_at"],
        "last_login_at": row["last_login_at"],
    }


_USER_WITH_TOTALS = (
    "SELECT u.*,"
    " COALESCE(SUM(o.charge_cents), 0) AS charged_cents,"
    " COALESCE(SUM(o.refunded_cents), 0) AS refunded_cents,"
    " COUNT(o.id) AS order_count"
    " FROM users u LEFT JOIN orders o ON o.user_id = u.id"
)


_ORDER_WITH_USER = (
    "SELECT o.*, u.public_id AS user_public_id, u.username AS username,"
    " u.email AS email, s.name AS service_name"
    " FROM orders o LEFT JOIN users u ON u.id = o.user_id"
    " LEFT JOIN services s ON s.code = o.service_code"
)


def _order_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    """Admin order view: public order fields plus the owning account."""
    return {
        "public_id": row["public_id"],
        "short_id": "#" + str(row["public_id"])[:10],
        "status": row["status"],
        "platform": row["platform"],
        "service_code": row["service_code"],
        "service_name": _row_get(row, "service_name") or row["service_code"],
        "target_url": row["target_url"],
        "target_id": row["target_id"],
        "target_kind": row["target_kind"],
        "quantity": row["quantity"],
        "charge_cents": int(row["charge_cents"]),
        "refunded_cents": int(row["refunded_cents"]),
        "cost_cents": int(row["cost_cents"]),
        "delivered_quantity": row["delivered_quantity"],
        "drip_runs": row["drip_runs"],
        "drip_interval_minutes": row["drip_interval_minutes"],
        "attempts": row["attempts"],
        "max_attempts": row["max_attempts"],
        "provider_ref": row["provider_ref"],
        "last_error": row["last_error"],
        "external_ref": row["external_ref"],
        "user_public_id": _row_get(row, "user_public_id"),
        "username": _row_get(row, "username"),
        "email": _row_get(row, "email"),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "completed_at": row["completed_at"],
    }


async def _order_row(request: Request, public_id: str) -> Any:
    row = await request.app.state.db.fetchone(
        f"{_ORDER_WITH_USER} WHERE o.public_id = ?", (public_id,)
    )
    if row is None:
        raise HTTPException(status_code=404, detail="order not found")
    return row


def _service_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    """Admin catalog view: cost, price, margin, provider and the flags."""
    price = int(row["price_per_1000_cents"])
    cost = int(row["cost_per_1000_cents"])
    margin_cents = price - cost
    margin_bps = (margin_cents * 10000 // price) if price > 0 else 0
    return {
        "code": row["code"],
        "public_id": row["public_id"],
        "platform": row["platform"],
        "target_kind": row["target_kind"],
        "action": row["action"],
        "name": row["name"],
        "description": row["description"],
        "min_quantity": row["min_quantity"],
        "max_quantity": row["max_quantity"],
        "price_per_1000_cents": price,
        "cost_per_1000_cents": cost,
        "margin_cents": margin_cents,
        "margin_pct": round(margin_bps / 100.0, 2),
        "margin_bps": margin_bps,
        "provider_code": row["provider_code"],
        "provider_name": _row_get(row, "provider_name"),
        "provider_service_id": row["provider_service_id"],
        "fallback_provider_code": row["fallback_provider_code"],
        "fallback_provider_service_id": row["fallback_provider_service_id"],
        "enabled": bool(row["enabled"]),
        "category_id": row["category_id"],
        "category_name": _row_get(row, "category_name"),
        "tier": row["tier"],
        "refill_days": row["refill_days"],
        "start_time_text": row["start_time_text"],
        "avg_time_minutes": row["avg_time_minutes"],
        "drip_feed_allowed": bool(row["drip_feed_allowed"]),
        "cancel_allowed": bool(row["cancel_allowed"]),
        "tags": row["tags"],
        "sort_order": row["sort_order"],
        "created_at": row["created_at"],
    }


_SERVICE_WITH_NAMES = (
    "SELECT s.*, c.name AS category_name, p.name AS provider_name"
    " FROM services s"
    " LEFT JOIN categories c ON c.id = s.category_id"
    " LEFT JOIN providers p ON p.code = s.provider_code"
)


async def _service_row(request: Request, code: str) -> Any:
    row = await request.app.state.db.fetchone(
        f"{_SERVICE_WITH_NAMES} WHERE s.code = ?", (code,)
    )
    if row is None:
        raise HTTPException(status_code=404, detail="unknown service")
    return row


def _category_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "platform": row["platform"],
        "name": row["name"],
        "sort_order": row["sort_order"],
        "enabled": bool(row["enabled"]),
        "created_at": row["created_at"],
        "service_count": _as_int(row, "service_count"),
    }


def _price_rule_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "service_code": row["service_code"],
        "role": row["role"],
        "min_quantity": row["min_quantity"],
        "discount_bps": row["discount_bps"],
        "enabled": bool(row["enabled"]),
        "created_at": row["created_at"],
    }


def _deposit_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    amount_cents = int(row["amount_cents"])
    bonus_cents = _as_int(row, "bonus_cents")
    approved = row["status"] == "approved"
    return {
        "id": row["id"],
        "public_id": _row_get(row, "public_id"),
        "amount_cents": amount_cents,
        "method": row["method"],
        "method_code": _row_get(row, "method_code"),
        "bonus_cents": bonus_cents,
        "added_cents": amount_cents + bonus_cents if approved else 0,
        "reference": row["reference"],
        "status": row["status"],
        "created_at": row["created_at"],
        "decided_at": row["decided_at"],
        "decided_by": _row_get(row, "decided_by_username"),
        "note": row["note"],
        "user_public_id": _row_get(row, "user_public_id"),
        "username": _row_get(row, "username"),
        "email": _row_get(row, "email"),
    }


_DEPOSIT_WITH_USER = (
    "SELECT d.*, u.public_id AS user_public_id, u.username AS username,"
    " u.email AS email,"
    " a.username AS decided_by_username"
    " FROM deposit_requests d"
    " JOIN users u ON u.id = d.user_id"
    " LEFT JOIN users a ON a.id = d.decided_by"
)


def _wallet_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    """One wallet journal row with its customer-facing ``T-`` id."""
    order_public_id = _row_get(row, "order_public_id")
    return {
        "id": row["id"],
        "t_id": "T-" + str(row["id"]),
        "user_public_id": _row_get(row, "user_public_id"),
        "username": _row_get(row, "username"),
        "email": _row_get(row, "email"),
        "kind": row["kind"],
        "amount_cents": int(row["amount_cents"]),
        "balance_after_cents": int(row["balance_after_cents"]),
        "order_id": row["order_id"],
        "order_public_id": order_public_id,
        "order_short_id": (
            "#" + str(order_public_id)[:10] if order_public_id else None
        ),
        "note": row["note"],
        "created_by": _row_get(row, "created_by_username"),
        "created_by_user_id": row["created_by"],
        "created_at": row["created_at"],
    }


_WALLET_WITH_USER = (
    "SELECT w.*, u.public_id AS user_public_id, u.username AS username,"
    " u.email AS email, o.public_id AS order_public_id,"
    " c.username AS created_by_username"
    " FROM wallet_transactions w"
    " JOIN users u ON u.id = w.user_id"
    " LEFT JOIN orders o ON o.id = w.order_id"
    " LEFT JOIN users c ON c.id = w.created_by"
)


def _ticket_summary(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "type": "ticket",
        "public_id": row["public_id"],
        "subject": row["subject"],
        "category": row["category"],
        "priority": row["priority"],
        "status": row["status"],
        "user_public_id": _row_get(row, "user_public_id"),
        "username": _row_get(row, "username"),
        "email": _row_get(row, "email"),
        "order_public_id": _row_get(row, "order_public_id"),
        "updated_at": row["updated_at"],
    }


def _refill_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "status": row["status"],
        "created_at": row["created_at"],
        "decided_at": row["decided_at"],
        "note": row["note"],
        "order_public_id": _row_get(row, "order_public_id"),
        "user_public_id": _row_get(row, "user_public_id"),
        "username": _row_get(row, "username"),
    }


_REFILL_WITH_ORDER = (
    "SELECT r.*, o.public_id AS order_public_id, u.public_id AS user_public_id,"
    " u.username AS username"
    " FROM refill_requests r"
    " JOIN orders o ON o.id = r.order_id"
    " JOIN users u ON u.id = r.user_id"
)


# --------------------------------------------------------------------------- #
# Users, bans and roles
# --------------------------------------------------------------------------- #
@router.get("/users")
async def list_users(
    request: Request,
    search: str | None = Query(default=None, max_length=MAX_SEARCH_CHARS),
    role: Role | None = None,
    user_status: UserStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[dict[str, Any]]:
    """Accounts with balance and lifetime spend, newest first.

    ``total_spent_cents`` is ``charge_cents - refunded_cents`` summed over the
    account's orders, i.e. what the customer actually paid.
    """
    clauses: list[str] = []
    params: list[Any] = []
    term = _clean_term(search)
    if term:
        clauses.append(_user_filter_clause("u"))
        params.extend(_user_filter_params(term))
    if role is not None:
        clauses.append("u.role = ?")
        params.append(role.value)
    if user_status is not None:
        clauses.append("u.status = ?")
        params.append(user_status.value)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    params.extend([limit, offset])
    rows = await request.app.state.db.fetchall(
        f"{_USER_WITH_TOTALS}{where} GROUP BY u.id ORDER BY u.id DESC"
        " LIMIT ? OFFSET ?",
        params,
    )
    return [_user_payload(row) for row in rows]


@router.get("/users/{public_id}")
async def get_user(
    public_id: str,
    request: Request,
    tab: Literal["orders", "payments", "wallet", "tickets"] = "orders",
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """One account plus one paginated tab of its records.

    ``items``/``total``/``counts`` drive the drawer tabs (25 per page). The
    legacy ``orders`` and ``wallet_transactions`` keys keep the last 20 rows so
    older callers keep working.
    """
    db = request.app.state.db
    row = await db.fetchone(
        f"{_USER_WITH_TOTALS} WHERE u.public_id = ? GROUP BY u.id", (public_id,)
    )
    if row is None:
        raise HTTPException(status_code=404, detail="user not found")
    user_id = int(row["id"])
    orders = await db.fetchall(
        f"{_ORDER_WITH_USER} WHERE o.user_id = ? ORDER BY o.id DESC LIMIT 20",
        (user_id,),
    )
    wallet = await db.fetchall(
        "SELECT * FROM wallet_transactions WHERE user_id = ? ORDER BY id DESC LIMIT 20",
        (user_id,),
    )

    counts_row = await db.fetchone(
        "SELECT"
        " (SELECT COUNT(*) FROM orders WHERE user_id = ?) AS orders,"
        " (SELECT COUNT(*) FROM deposit_requests WHERE user_id = ?) AS payments,"
        " (SELECT COUNT(*) FROM wallet_transactions WHERE user_id = ?) AS wallet,"
        " (SELECT COUNT(*) FROM tickets WHERE user_id = ?) AS tickets",
        (user_id, user_id, user_id, user_id),
    )
    counts = {
        "orders": int(counts_row["orders"]),
        "payments": int(counts_row["payments"]),
        "wallet": int(counts_row["wallet"]),
        "tickets": int(counts_row["tickets"]),
    }

    items: list[dict[str, Any]] = []
    total = counts[tab]
    if tab == "orders":
        page = await db.fetchall(
            f"{_ORDER_WITH_USER} WHERE o.user_id = ? ORDER BY o.id DESC"
            " LIMIT ? OFFSET ?",
            (user_id, limit, offset),
        )
        items = [_order_payload(entry) for entry in page]
    elif tab == "payments":
        page = await db.fetchall(
            f"{_DEPOSIT_WITH_USER} WHERE d.user_id = ? ORDER BY d.id DESC"
            " LIMIT ? OFFSET ?",
            (user_id, limit, offset),
        )
        items = [_deposit_payload(entry) for entry in page]
    elif tab == "wallet":
        page = await db.fetchall(
            f"{_WALLET_WITH_USER} WHERE w.user_id = ? ORDER BY w.id DESC"
            " LIMIT ? OFFSET ?",
            (user_id, limit, offset),
        )
        items = [_wallet_payload(entry) for entry in page]
    else:
        page = await db.fetchall(
            "SELECT t.*, u.public_id AS user_public_id, u.username AS username,"
            " u.email AS email, o.public_id AS order_public_id"
            " FROM tickets t JOIN users u ON u.id = t.user_id"
            " LEFT JOIN orders o ON o.id = t.order_id"
            " WHERE t.user_id = ? ORDER BY t.updated_at DESC, t.id DESC"
            " LIMIT ? OFFSET ?",
            (user_id, limit, offset),
        )
        items = [_ticket_summary(entry) for entry in page]

    payload = _user_payload(row)
    payload["orders"] = [_order_payload(order) for order in orders]
    payload["wallet_transactions"] = [
        WalletTransactionView.from_row(entry).model_dump() for entry in wallet
    ]
    payload["tab"] = tab
    payload["items"] = items
    payload["total"] = total
    payload["counts"] = counts
    return payload


@router.post("/users/{public_id}/ban")
async def ban_user(
    public_id: str,
    payload: BanUserRequest,
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Ban an account and drop every session it still holds."""
    db = request.app.state.db
    if admin is not None and admin.public_id == public_id:
        raise HTTPException(status_code=400, detail="an admin cannot ban themselves")
    row = await _require_user(request, public_id)
    if row["status"] == UserStatus.BANNED.value:
        raise HTTPException(status_code=409, detail="user is already banned")
    async with db.transaction() as conn:
        cursor = await conn.execute(
            "UPDATE users SET status = ?, updated_at = ? WHERE id = ? AND status != ?",
            (UserStatus.BANNED.value, iso(), row["id"], UserStatus.BANNED.value),
        )
        if (cursor.rowcount or 0) == 0:
            raise HTTPException(status_code=409, detail="user is already banned")
        sessions = await conn.execute(
            "DELETE FROM sessions WHERE user_id = ?", (row["id"],)
        )
        await audit_record(
            conn,
            actor=_actor(admin),
            action="user.ban",
            entity_type="user",
            entity_id=public_id,
            before={"status": row["status"]},
            after={
                "status": UserStatus.BANNED.value,
                "reason": payload.reason,
                "sessions_deleted": sessions.rowcount or 0,
            },
            ip=_client_ip(request),
        )
    return {
        "public_id": public_id,
        "status": UserStatus.BANNED.value,
        "sessions_deleted": sessions.rowcount or 0,
    }


@router.post("/users/{public_id}/unban")
async def unban_user(
    public_id: str,
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Restore an account to ``active``. Sessions are not resurrected."""
    db = request.app.state.db
    row = await _require_user(request, public_id)
    if row["status"] == UserStatus.ACTIVE.value:
        raise HTTPException(status_code=409, detail="user is not banned")
    async with db.transaction() as conn:
        cursor = await conn.execute(
            "UPDATE users SET status = ?, updated_at = ? WHERE id = ? AND status = ?",
            (UserStatus.ACTIVE.value, iso(), row["id"], UserStatus.BANNED.value),
        )
        if (cursor.rowcount or 0) == 0:
            raise HTTPException(status_code=409, detail="user is not banned")
        await audit_record(
            conn,
            actor=_actor(admin),
            action="user.unban",
            entity_type="user",
            entity_id=public_id,
            before={"status": row["status"]},
            after={"status": UserStatus.ACTIVE.value},
            ip=_client_ip(request),
        )
    return {"public_id": public_id, "status": UserStatus.ACTIVE.value}


@router.post("/users/{public_id}/role")
async def set_user_role(
    public_id: str,
    payload: RoleUpdateRequest,
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Change a role, keeping at least one active administrator."""
    db = request.app.state.db
    row = await _require_user(request, public_id)
    new_role = payload.role
    if row["role"] == new_role.value:
        return {"public_id": public_id, "role": new_role.value}

    if admin is not None and admin.public_id == public_id and new_role is not Role.ADMIN:
        raise HTTPException(
            status_code=400, detail="an admin cannot remove their own admin role"
        )

    if row["role"] == Role.ADMIN.value and new_role is not Role.ADMIN:
        if row["status"] == UserStatus.ACTIVE.value:
            count = await db.fetchone(
                "SELECT COUNT(*) AS n FROM users WHERE role = ? AND status = ?",
                (Role.ADMIN.value, UserStatus.ACTIVE.value),
            )
            if int(count["n"]) <= 1:
                raise HTTPException(
                    status_code=400,
                    detail="at least one active admin must remain",
                )

    async with db.transaction() as conn:
        await conn.execute(
            "UPDATE users SET role = ?, updated_at = ? WHERE id = ?",
            (new_role.value, iso(), row["id"]),
        )
        await audit_record(
            conn,
            actor=_actor(admin),
            action="user.role",
            entity_type="user",
            entity_id=public_id,
            before={"role": row["role"]},
            after={"role": new_role.value},
            ip=_client_ip(request),
        )
    return {"public_id": public_id, "role": new_role.value}


@router.post("/users/{public_id}/balance")
async def adjust_balance(
    public_id: str,
    payload: BalanceAdjustRequest,
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Credit (positive) or debit (negative) an account, journaled in the wallet."""
    db = request.app.state.db
    settings = request.app.state.settings
    row = await _require_user(request, public_id)
    kind = (
        WalletKind.ADMIN_CREDIT
        if payload.amount_cents > 0
        else WalletKind.ADMIN_DEBIT
    )
    try:
        async with db.transaction() as conn:
            balance_after = await wallet_apply(
                conn,
                int(row["id"]),
                payload.amount_cents,
                kind,
                note=payload.note,
                created_by=_actor_id(admin),
            )
            if payload.amount_cents < 0:
                await maybe_balance_low(
                    conn, int(row["id"]), balance_after, settings
                )
            await audit_record(
                conn,
                actor=_actor(admin),
                action="user.balance_adjust",
                entity_type="user",
                entity_id=public_id,
                before={"balance_cents": int(row["balance_cents"])},
                after={
                    "balance_cents": balance_after,
                    "amount_cents": payload.amount_cents,
                    "kind": kind.value,
                    "note": payload.note,
                },
                ip=_client_ip(request),
            )
    except InsufficientFunds as exc:
        raise HTTPException(
            status_code=400,
            detail=(
                f"debit would make the balance negative: "
                f"{exc.balance_cents} cents available"
            ),
        ) from exc
    return {
        "public_id": public_id,
        "balance_cents": balance_after,
        "amount_cents": payload.amount_cents,
        "kind": kind.value,
    }


# --------------------------------------------------------------------------- #
# Deposits
# --------------------------------------------------------------------------- #
@router.get("/deposits")
async def list_deposits(
    request: Request,
    deposit_status: Literal["pending", "approved", "rejected"] | None = Query(
        default=None, alias="status"
    ),
    q: str | None = Query(default=None, max_length=MAX_SEARCH_CHARS),
    method_code: str | None = Query(default=None, max_length=64),
    user: str | None = Query(default=None, max_length=MAX_SEARCH_CHARS),
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = Query(default=None, max_length=100),
    min_cents: int | None = Query(default=None, ge=0),
    max_cents: int | None = Query(default=None, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """Deposit requests: ``{deposits, total, counts}``.

    ``q`` matches the payment id (``F-10001`` or ``10001``), username, email,
    method name or transfer reference. ``counts`` are the per-status totals for
    the same filters, ignoring the ``status`` filter itself.
    """
    clauses: list[str] = []
    params: list[Any] = []

    text = _clean_term(q)
    if text:
        parts: list[str] = []
        search_params: list[Any] = []
        payment_number = _payment_id_query(text)
        if payment_number:
            parts.append("d.public_id LIKE ? ESCAPE '\\'")
            search_params.append(_like("F-" + payment_number, prefix=True))
        parts.append(_user_filter_clause("u"))
        search_params.extend(_user_filter_params(text))
        parts.append("d.method LIKE ? ESCAPE '\\'")
        search_params.append(_like(text))
        parts.append("d.method_code LIKE ? ESCAPE '\\'")
        search_params.append(_like(text))
        parts.append("d.reference LIKE ? ESCAPE '\\'")
        search_params.append(_like(text))
        clauses.append("(" + " OR ".join(parts) + ")")
        params.extend(search_params)

    user_term = _clean_term(user)
    if user_term:
        clauses.append(_user_filter_clause("u"))
        params.extend(_user_filter_params(user_term))
    method = _clean_term(method_code)
    if method:
        clauses.append("d.method_code = ?")
        params.append(method)
    if from_:
        clauses.append("d.created_at >= ?")
        params.append(from_)
    if to:
        clauses.append("d.created_at <= ?")
        params.append(to)
    if min_cents is not None:
        clauses.append("d.amount_cents >= ?")
        params.append(min_cents)
    if max_cents is not None:
        clauses.append("d.amount_cents <= ?")
        params.append(max_cents)
    where_without_status = f" WHERE {' AND '.join(clauses)}" if clauses else ""

    count_params = list(params)
    status_params: list[Any] = []
    if deposit_status is not None:
        clauses.append("d.status = ?")
        status_params.append(deposit_status)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""

    counts_row = await request.app.state.db.fetchone(
        "SELECT"
        " COALESCE(SUM(CASE WHEN d.status = 'pending' THEN 1 ELSE 0 END), 0) AS pending,"
        " COALESCE(SUM(CASE WHEN d.status = 'approved' THEN 1 ELSE 0 END), 0) AS approved,"
        " COALESCE(SUM(CASE WHEN d.status = 'rejected' THEN 1 ELSE 0 END), 0) AS rejected"
        " FROM deposit_requests d JOIN users u ON u.id = d.user_id"
        f"{where_without_status}",
        count_params,
    )
    count = await request.app.state.db.fetchone(
        "SELECT COUNT(*) AS n FROM deposit_requests d"
        " JOIN users u ON u.id = d.user_id"
        f"{where}",
        [*params, *status_params],
    )
    total = int(count["n"]) if count is not None else 0
    payment_exact = _numeric_id_query(text, "F-")
    order_by = "d.id DESC"
    order_params: list[Any] = []
    if payment_exact is not None:
        order_by = (
            "CASE WHEN lower(d.public_id) = lower(?) THEN 0 ELSE 1 END,"
            " d.id DESC"
        )
        order_params.append("F-" + payment_exact)
    rows = await request.app.state.db.fetchall(
        f"{_DEPOSIT_WITH_USER}{where} ORDER BY {order_by} LIMIT ? OFFSET ?",
        [*params, *status_params, *order_params, limit, offset],
    )
    return {
        "deposits": [_deposit_payload(row) for row in rows],
        "total": total,
        "counts": {
            "pending": int(counts_row["pending"]),
            "approved": int(counts_row["approved"]),
            "rejected": int(counts_row["rejected"]),
        },
    }


@router.get("/deposits/{deposit_id}")
async def get_deposit(deposit_id: int, request: Request) -> dict[str, Any]:
    """One deposit request with the same fields as a list row."""
    row = await request.app.state.db.fetchone(
        f"{_DEPOSIT_WITH_USER} WHERE d.id = ?", (deposit_id,)
    )
    if row is None:
        raise HTTPException(status_code=404, detail="deposit not found")
    return _deposit_payload(row)


@router.get("/wallet-transactions")
async def list_wallet_transactions(
    request: Request,
    q: str | None = Query(default=None, max_length=MAX_SEARCH_CHARS),
    user: str | None = Query(default=None, max_length=MAX_SEARCH_CHARS),
    kind: WalletKind | None = None,
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = Query(default=None, max_length=100),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """Wallet journal rows: ``{transactions, total}``.

    ``q`` matches the ``T-`` id (with or without ``T-``), username, email or
    note. Rows carry their linked order public id and the admin who created
    them (when a wallet operation was manual).
    """
    clauses: list[str] = []
    params: list[Any] = []
    text = _clean_term(q)
    if text:
        parts: list[str] = []
        search_params: list[Any] = []
        wallet_number = _wallet_id_query(text)
        if wallet_number:
            if text[:2].upper() == "T-":
                # "T-42" is a complete id, so it must not also match T-420.
                parts.append("CAST(w.id AS TEXT) = ?")
                search_params.append(wallet_number)
            else:
                parts.append("CAST(w.id AS TEXT) LIKE ? ESCAPE '\\'")
                search_params.append(_like(wallet_number, prefix=True))
                parts.append("CAST(w.id AS TEXT) = ?")
                search_params.append(wallet_number)
        parts.append(_user_filter_clause("u"))
        search_params.extend(_user_filter_params(text))
        parts.append("w.note LIKE ? ESCAPE '\\'")
        search_params.append(_like(text))
        clauses.append("(" + " OR ".join(parts) + ")")
        params.extend(search_params)
    user_term = _clean_term(user)
    if user_term:
        clauses.append(_user_filter_clause("u"))
        params.extend(_user_filter_params(user_term))
    if kind is not None:
        clauses.append("w.kind = ?")
        params.append(kind.value)
    if from_:
        clauses.append("w.created_at >= ?")
        params.append(from_)
    if to:
        clauses.append("w.created_at <= ?")
        params.append(to)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    count = await request.app.state.db.fetchone(
        "SELECT COUNT(*) AS n FROM wallet_transactions w"
        " JOIN users u ON u.id = w.user_id"
        f"{where}",
        params,
    )
    total = int(count["n"]) if count is not None else 0
    wallet_exact = _numeric_id_query(text, "T-")
    order_by = "w.id DESC"
    order_params: list[Any] = []
    if wallet_exact is not None:
        order_by = "CASE WHEN w.id = ? THEN 0 ELSE 1 END, w.id DESC"
        order_params.append(wallet_exact)
    rows = await request.app.state.db.fetchall(
        f"{_WALLET_WITH_USER}{where} ORDER BY {order_by} LIMIT ? OFFSET ?",
        [*params, *order_params, limit, offset],
    )
    return {
        "transactions": [_wallet_payload(row) for row in rows],
        "total": total,
    }


@router.get("/search")
async def admin_search(
    request: Request,
    q: str = Query(min_length=2, max_length=MAX_SEARCH_CHARS),
) -> dict[str, list[dict[str, Any]]]:
    """One lookup box for every customer record, at most 8 rows per group.

    The query is a bound parameter everywhere, with ``%``, ``_`` and ``\\``
    escaped in each ``LIKE`` pattern. An exact id match is ordered first in its
    group and flagged with ``exact``.
    """
    term = _clean_term(q)
    empty: dict[str, list[dict[str, Any]]] = {
        "users": [],
        "orders": [],
        "payments": [],
        "wallet_transactions": [],
        "tickets": [],
    }
    if len(term) < 2:
        return empty
    db = request.app.state.db
    pattern = _like(term)
    order_term = _order_id_query(term) or term
    payment_number = _payment_id_query(term)
    wallet_number = _wallet_id_query(term)

    user_rows = await db.fetchall(
        "SELECT * FROM users u"
        f" WHERE {_user_filter_clause('u')}"
        " ORDER BY CASE WHEN lower(u.public_id) = lower(?) THEN 0 ELSE 1 END,"
        " u.id DESC LIMIT 8",
        [*_user_filter_params(term), term],
    )
    users: list[dict[str, Any]] = []
    for row in user_rows:
        users.append(
            {
                "type": "user",
                "public_id": row["public_id"],
                "username": row["username"],
                "email": row["email"],
                "role": row["role"],
                "status": row["status"],
                "balance_cents": int(row["balance_cents"]),
                "exact": row["public_id"].lower() == term.lower(),
            }
        )

    order_parts = ["o.public_id LIKE ? ESCAPE '\\'"]
    order_params: list[Any] = [_like(order_term, prefix=True)]
    order_parts.append("s.name LIKE ? ESCAPE '\\'")
    order_params.append(pattern)
    order_parts.append("o.provider_ref LIKE ? ESCAPE '\\'")
    order_params.append(pattern)
    order_parts.append("u.username LIKE ? ESCAPE '\\'")
    order_params.append(pattern)
    order_parts.append("u.email LIKE ? ESCAPE '\\'")
    order_params.append(pattern)
    order_rows = await db.fetchall(
        f"{_ORDER_WITH_USER} WHERE ({' OR '.join(order_parts)})"
        " ORDER BY CASE WHEN lower(o.public_id) = lower(?) THEN 0 ELSE 1 END,"
        " o.id DESC LIMIT 8",
        [*order_params, order_term],
    )
    orders: list[dict[str, Any]] = []
    for row in order_rows:
        payload = _order_payload(row)
        payload["type"] = "order"
        payload["exact"] = str(row["public_id"]).lower() == order_term.lower()
        orders.append(payload)

    payment_parts = ["u.username LIKE ? ESCAPE '\\'", "u.email LIKE ? ESCAPE '\\'"]
    payment_params: list[Any] = [pattern, pattern]
    if payment_number:
        payment_parts.append("d.public_id LIKE ? ESCAPE '\\'")
        payment_params.append(_like("F-" + payment_number, prefix=True))
    payment_parts.append("d.method LIKE ? ESCAPE '\\'")
    payment_params.append(pattern)
    payment_parts.append("d.reference LIKE ? ESCAPE '\\'")
    payment_params.append(pattern)
    payment_rows = await db.fetchall(
        f"{_DEPOSIT_WITH_USER} WHERE ({' OR '.join(payment_parts)})"
        " ORDER BY CASE WHEN lower(d.public_id) = lower(?) THEN 0 ELSE 1 END,"
        " d.id DESC LIMIT 8",
        [*payment_params, "F-" + payment_number],
    )
    payments: list[dict[str, Any]] = []
    for row in payment_rows:
        payload = _deposit_payload(row)
        payload["type"] = "payment"
        expected = ("F-" + payment_number).lower()
        payload["exact"] = str(row["public_id"]).lower() in {
            expected,
            payment_number.lower(),
        }
        payments.append(payload)

    wallet_parts = ["u.username LIKE ? ESCAPE '\\'", "u.email LIKE ? ESCAPE '\\'",
                    "w.note LIKE ? ESCAPE '\\'"]
    wallet_params: list[Any] = [pattern, pattern, pattern]
    if wallet_number:
        wallet_parts.append("CAST(w.id AS TEXT) LIKE ? ESCAPE '\\'")
        wallet_params.append(_like(wallet_number, prefix=True))
    wallet_rows = await db.fetchall(
        f"{_WALLET_WITH_USER} WHERE ({' OR '.join(wallet_parts)})"
        " ORDER BY CASE WHEN CAST(w.id AS TEXT) = ? THEN 0 ELSE 1 END,"
        " w.id DESC LIMIT 8",
        [*wallet_params, wallet_number],
    )
    wallet_transactions: list[dict[str, Any]] = []
    for row in wallet_rows:
        payload = _wallet_payload(row)
        payload["type"] = "wallet_transaction"
        payload["exact"] = wallet_number.isdigit() and str(row["id"]) == wallet_number
        wallet_transactions.append(payload)

    ticket_parts = [
        "t.public_id LIKE ? ESCAPE '\\'",
        "t.subject LIKE ? ESCAPE '\\'",
        "u.username LIKE ? ESCAPE '\\'",
        "u.email LIKE ? ESCAPE '\\'",
    ]
    ticket_params: list[Any] = [
        _like(order_term, prefix=True), pattern, pattern, pattern,
    ]
    ticket_rows = await db.fetchall(
        "SELECT t.*, u.public_id AS user_public_id, u.username AS username,"
        " u.email AS email, o.public_id AS order_public_id"
        " FROM tickets t JOIN users u ON u.id = t.user_id"
        " LEFT JOIN orders o ON o.id = t.order_id"
        f" WHERE ({' OR '.join(ticket_parts)})"
        " ORDER BY CASE WHEN lower(t.public_id) = lower(?) THEN 0 ELSE 1 END,"
        " t.updated_at DESC, t.id DESC LIMIT 8",
        [*ticket_params, order_term],
    )
    tickets: list[dict[str, Any]] = []
    for row in ticket_rows:
        tickets.append(
            {
                "type": "ticket",
                "public_id": row["public_id"],
                "subject": row["subject"],
                "category": row["category"],
                "priority": row["priority"],
                "status": row["status"],
                "user_public_id": row["user_public_id"],
                "username": row["username"],
                "email": row["email"],
                "order_public_id": row["order_public_id"],
                "updated_at": row["updated_at"],
                "exact": str(row["public_id"]).lower() == order_term.lower(),
            }
        )

    return {
        "users": users,
        "orders": orders,
        "payments": payments,
        "wallet_transactions": wallet_transactions,
        "tickets": tickets,
    }


@router.post("/deposits/{deposit_id}/approve")
async def approve_deposit(
    deposit_id: int,
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Credit the deposit once: the status flip and the wallet credit commit together."""
    db = request.app.state.db
    async with db.transaction() as conn:
        async with conn.execute(
            "SELECT * FROM deposit_requests WHERE id = ?", (deposit_id,)
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="deposit not found")
        if row["status"] != "pending":
            raise HTTPException(
                status_code=409, detail=f"deposit is already {row['status']}"
            )
        # The bonus percentage is read at approval time: the operator may have
        # changed it after the customer sent the request.
        bonus_bps = 0
        if row["method_code"]:
            async with conn.execute(
                "SELECT bonus_bps FROM payment_methods WHERE code = ?",
                (row["method_code"],),
            ) as cur:
                method = await cur.fetchone()
            if method is not None:
                bonus_bps = int(method["bonus_bps"])
        bonus_cents = (int(row["amount_cents"]) * bonus_bps) // 10000
        public_id = row["public_id"] or f"#{deposit_id}"
        cursor = await conn.execute(
            "UPDATE deposit_requests SET status = 'approved', decided_at = ?,"
            " decided_by = ?, bonus_cents = ? WHERE id = ? AND status = 'pending'",
            (iso(), _actor_id(admin), bonus_cents, deposit_id),
        )
        if (cursor.rowcount or 0) == 0:
            raise HTTPException(status_code=409, detail="deposit is no longer pending")
        balance_after = await wallet_apply(
            conn,
            int(row["user_id"]),
            int(row["amount_cents"]),
            WalletKind.DEPOSIT,
            note=f"deposit approved #{deposit_id}",
            created_by=_actor_id(admin),
        )
        if bonus_cents > 0:
            # A separate journal row, in the same transaction as the credit.
            balance_after = await wallet_apply(
                conn,
                int(row["user_id"]),
                bonus_cents,
                WalletKind.DEPOSIT,
                note=f"Bonus for deposit {public_id}",
                created_by=_actor_id(admin),
            )
        await audit_record(
            conn,
            actor=_actor(admin),
            action="deposit.approve",
            entity_type="deposit",
            entity_id=deposit_id,
            before={"status": "pending"},
            after={
                "status": "approved",
                "public_id": public_id,
                "amount_cents": int(row["amount_cents"]),
                "bonus_bps": bonus_bps,
                "bonus_cents": bonus_cents,
                "balance_cents": balance_after,
            },
            ip=_client_ip(request),
        )
        await notify_deposit(
            conn,
            event=NotificationEvent.DEPOSIT_APPROVED.value,
            user_id=int(row["user_id"]),
            deposit_id=deposit_id,
            amount_cents=int(row["amount_cents"]),
        )
    decided = await db.fetchone(
        f"{_DEPOSIT_WITH_USER} WHERE d.id = ?", (deposit_id,)
    )
    payload = _deposit_payload(decided)
    payload["balance_cents"] = balance_after
    return payload


@router.post("/deposits/{deposit_id}/reject")
async def reject_deposit(
    deposit_id: int,
    payload: NoteRequest,
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Reject a pending deposit. No money moves."""
    db = request.app.state.db
    async with db.transaction() as conn:
        async with conn.execute(
            "SELECT * FROM deposit_requests WHERE id = ?", (deposit_id,)
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="deposit not found")
        if row["status"] != "pending":
            raise HTTPException(
                status_code=409, detail=f"deposit is already {row['status']}"
            )
        cursor = await conn.execute(
            "UPDATE deposit_requests SET status = 'rejected', decided_at = ?,"
            " decided_by = ?, note = ? WHERE id = ? AND status = 'pending'",
            (iso(), _actor_id(admin), payload.note, deposit_id),
        )
        if (cursor.rowcount or 0) == 0:
            raise HTTPException(status_code=409, detail="deposit is no longer pending")
        await audit_record(
            conn,
            actor=_actor(admin),
            action="deposit.reject",
            entity_type="deposit",
            entity_id=deposit_id,
            before={"status": "pending"},
            after={
                "status": "rejected",
                "amount_cents": int(row["amount_cents"]),
                "note": payload.note,
            },
            ip=_client_ip(request),
        )
        await notify_deposit(
            conn,
            event=NotificationEvent.DEPOSIT_REJECTED.value,
            user_id=int(row["user_id"]),
            deposit_id=deposit_id,
            amount_cents=int(row["amount_cents"]),
            note=payload.note,
        )
    decided = await db.fetchone(
        f"{_DEPOSIT_WITH_USER} WHERE d.id = ?", (deposit_id,)
    )
    return _deposit_payload(decided)


# --------------------------------------------------------------------------- #
# Payment methods
# --------------------------------------------------------------------------- #
#: No payment gateway adapter exists yet, so enabling a gateway method is
#: always refused until one is connected.
_GATEWAY_NOT_CONNECTED = "No payment gateway is connected yet"

_PAYMENT_METHOD_COLUMNS = (
    "code", "name", "description", "icon", "kind", "min_cents", "bonus_bps",
    "instructions", "enabled", "sort_order",
)
_BOOLEAN_PAYMENT_METHOD_FIELDS = frozenset({"enabled"})
#: Payment-method columns that accept ``NULL``; the rest must keep a value.
_NULLABLE_PAYMENT_METHOD_FIELDS = frozenset({"description", "icon", "instructions"})


def _payment_method_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "code": row["code"],
        "name": row["name"],
        "description": row["description"],
        "icon": row["icon"],
        "kind": row["kind"],
        "min_cents": int(row["min_cents"]),
        "bonus_bps": int(row["bonus_bps"]),
        "instructions": row["instructions"],
        "enabled": bool(row["enabled"]),
        "sort_order": int(row["sort_order"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _payment_method_db_value(field: str, value: Any) -> Any:
    if hasattr(value, "value"):  # PaymentMethodKind
        return value.value
    if field in _BOOLEAN_PAYMENT_METHOD_FIELDS and value is not None:
        return int(bool(value))
    return value


def _gateway_is_enabled(kind: str, enabled: bool) -> bool:
    return kind == PaymentMethodKind.GATEWAY.value and enabled


async def _payment_method_row(request: Request, code: str) -> Any:
    row = await request.app.state.db.fetchone(
        "SELECT * FROM payment_methods WHERE code = ?", (code,)
    )
    if row is None:
        raise HTTPException(status_code=404, detail="payment method not found")
    return row


@router.get("/payment-methods")
async def list_payment_methods(request: Request) -> list[dict[str, Any]]:
    """Every payment method, enabled or not, in operator sort order."""
    rows = await request.app.state.db.fetchall(
        "SELECT * FROM payment_methods ORDER BY sort_order, id"
    )
    return [_payment_method_payload(row) for row in rows]


@router.post("/payment-methods", status_code=201)
async def create_payment_method(
    payload: PaymentMethodCreateRequest,
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Add a payment method. Gateway methods can be saved but not enabled."""
    db = request.app.state.db
    if _gateway_is_enabled(payload.kind.value, payload.enabled):
        raise HTTPException(status_code=409, detail=_GATEWAY_NOT_CONNECTED)
    values = payload.model_dump()
    column_values = [
        _payment_method_db_value(field, values[field])
        for field in _PAYMENT_METHOD_COLUMNS
    ]
    columns = [*_PAYMENT_METHOD_COLUMNS, "created_at", "updated_at"]
    now = iso()
    try:
        async with db.transaction() as conn:
            await conn.execute(
                f"INSERT INTO payment_methods ({', '.join(columns)})"
                f" VALUES ({', '.join('?' for _ in columns)})",
                [*column_values, now, now],
            )
            await audit_record(
                conn,
                actor=_actor(admin),
                action="payment_method.create",
                entity_type="payment_method",
                entity_id=payload.code,
                after={
                    "code": payload.code,
                    "name": payload.name,
                    "kind": payload.kind.value,
                    "min_cents": payload.min_cents,
                    "bonus_bps": payload.bonus_bps,
                    "enabled": payload.enabled,
                    "sort_order": payload.sort_order,
                },
                ip=_client_ip(request),
            )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail=f"payment method {payload.code} already exists",
        ) from exc
    return _payment_method_payload(await _payment_method_row(request, payload.code))


@router.patch("/payment-methods/{code}")
async def patch_payment_method(
    code: str,
    payload: PaymentMethodPatchRequest,
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Change any field of a payment method; there is no delete endpoint."""
    db = request.app.state.db
    existing = await _payment_method_row(request, code)
    changes = {
        field: value
        for field, value in payload.model_dump(exclude_unset=True).items()
        if field in _PAYMENT_METHOD_COLUMNS
    }
    if "code" in changes and changes["code"] != code:
        # Deposit requests point at the code, so renaming it would lose the
        # bonus on their approval. Add a new method and disable this one instead.
        raise HTTPException(
            status_code=422,
            detail="the code of a payment method cannot be changed",
        )
    changes.pop("code", None)
    if not changes:
        return _payment_method_payload(existing)
    for field, value in changes.items():
        if value is None and field not in _NULLABLE_PAYMENT_METHOD_FIELDS:
            raise HTTPException(status_code=422, detail=f"{field} cannot be null")
    merged_kind = (
        changes["kind"].value if "kind" in changes else existing["kind"]
    )
    merged_enabled = (
        bool(changes["enabled"]) if "enabled" in changes
        else bool(existing["enabled"])
    )
    if _gateway_is_enabled(merged_kind, merged_enabled):
        raise HTTPException(status_code=409, detail=_GATEWAY_NOT_CONNECTED)
    assignments = ", ".join(f"{field} = ?" for field in changes)
    params = [
        _payment_method_db_value(field, value) for field, value in changes.items()
    ]
    try:
        async with db.transaction() as conn:
            await conn.execute(
                f"UPDATE payment_methods SET {assignments}, updated_at = ?"
                " WHERE code = ?",
                (*params, iso(), code),
            )
            await audit_record(
                conn,
                actor=_actor(admin),
                action="payment_method.update",
                entity_type="payment_method",
                entity_id=code,
                before={field: existing[field] for field in changes},
                after={
                    field: _payment_method_db_value(field, value)
                    for field, value in changes.items()
                },
                ip=_client_ip(request),
            )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail="that change collides with another payment method",
        ) from exc
    return _payment_method_payload(
        await _payment_method_row(request, changes.get("code") or code)
    )


# --------------------------------------------------------------------------- #
# Services
# --------------------------------------------------------------------------- #
@router.get("/services")
async def list_admin_services(request: Request) -> list[dict[str, Any]]:
    """The whole catalog, including disabled rows, with cost and margin."""
    rows = await request.app.state.db.fetchall(
        f"{_SERVICE_WITH_NAMES} ORDER BY s.sort_order, s.platform, s.code"
    )
    return [_service_payload(row) for row in rows]


_SERVICE_COLUMNS = (
    "platform", "target_kind", "action", "name", "description", "min_quantity",
    "max_quantity", "price_per_1000_cents", "cost_per_1000_cents",
    "provider_code", "enabled", "provider_service_id", "fallback_provider_code",
    "fallback_provider_service_id", "category_id", "tier", "refill_days",
    "start_time_text", "avg_time_minutes", "drip_feed_allowed",
    "cancel_allowed", "tags", "sort_order",
)
_BOOLEAN_SERVICE_FIELDS = frozenset(
    {"enabled", "drip_feed_allowed", "cancel_allowed"}
)
#: Service columns that accept ``NULL``; the rest must keep a value.
_NULLABLE_SERVICE_FIELDS = frozenset(
    {
        "provider_service_id",
        "fallback_provider_code",
        "fallback_provider_service_id",
        "category_id",
        "tier",
        "start_time_text",
        "avg_time_minutes",
        "tags",
    }
)


def _service_db_value(field: str, value: Any) -> Any:
    """Map a request field onto the value a service column stores."""
    if hasattr(value, "value"):  # Platform / TargetKind enums
        return value.value
    if field in _BOOLEAN_SERVICE_FIELDS and value is not None:
        return int(bool(value))
    return value


async def _validate_service_refs(request: Request, provider_code: str | None,
                                 category_id: int | None) -> None:
    db = request.app.state.db
    if provider_code is not None:
        if await db.get_provider(provider_code) is None:
            raise HTTPException(status_code=422, detail=f"unknown provider {provider_code}")
    if category_id is not None:
        row = await db.fetchone("SELECT 1 FROM categories WHERE id = ?", (category_id,))
        if row is None:
            raise HTTPException(status_code=422, detail=f"unknown category {category_id}")


@router.post("/services", status_code=201)
async def create_service(
    payload: ServiceCreateRequest,
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Create a catalog row. There is no delete endpoint: disable instead."""
    db = request.app.state.db
    await _validate_service_refs(request, payload.provider_code, payload.category_id)
    if payload.public_id is not None:
        clash = await db.fetchone(
            "SELECT 1 FROM services WHERE public_id = ?", (payload.public_id,)
        )
        if clash is not None:
            raise HTTPException(
                status_code=409, detail=f"public_id {payload.public_id} is already in use"
            )
    values = payload.model_dump()
    column_values = [_service_db_value(field, values[field]) for field in _SERVICE_COLUMNS]
    columns = ["code", *_SERVICE_COLUMNS, "public_id", "created_at"]
    try:
        async with db.transaction() as conn:
            if payload.public_id is not None:
                public_id = payload.public_id
            else:
                async with conn.execute(
                    "SELECT COALESCE(MAX(public_id), 1000) AS current FROM services"
                ) as cur:
                    current = await cur.fetchone()
                public_id = int(current["current"] or 1000) + 1
            await conn.execute(
                f"INSERT INTO services ({', '.join(columns)})"
                f" VALUES ({', '.join('?' for _ in columns)})",
                [payload.code, *column_values, public_id, iso()],
            )
            await audit_record(
                conn,
                actor=_actor(admin),
                action="service.create",
                entity_type="service",
                entity_id=payload.code,
                after={
                    "public_id": public_id,
                    "name": payload.name,
                    "price_per_1000_cents": payload.price_per_1000_cents,
                    "cost_per_1000_cents": payload.cost_per_1000_cents,
                    "provider_code": payload.provider_code,
                    "enabled": payload.enabled,
                },
                ip=_client_ip(request),
            )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=409, detail=f"service {payload.code} already exists"
        ) from exc
    return _service_payload(await _service_row(request, payload.code))


@router.patch("/services/{code}")
async def patch_service(
    code: str,
    payload: ServicePatchRequest,
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Change any editable catalog field on one service."""
    db = request.app.state.db
    existing = await _service_row(request, code)
    changes = {
        field: value
        for field, value in payload.model_dump(exclude_unset=True).items()
        if field in (*_SERVICE_COLUMNS, "public_id")
    }
    if not changes:
        return _service_payload(existing)
    for field, value in changes.items():
        if value is None and field not in _NULLABLE_SERVICE_FIELDS:
            raise HTTPException(
                status_code=422, detail=f"{field} cannot be null"
            )
    await _validate_service_refs(
        request,
        changes.get("provider_code"),
        changes.get("category_id"),
    )
    merged_min = changes.get("min_quantity", existing["min_quantity"])
    merged_max = changes.get("max_quantity", existing["max_quantity"])
    if merged_max < merged_min:
        raise HTTPException(
            status_code=422,
            detail="max_quantity must be greater than or equal to min_quantity",
        )
    if "public_id" in changes and changes["public_id"] != existing["public_id"]:
        clash = await db.fetchone(
            "SELECT 1 FROM services WHERE public_id = ?", (changes["public_id"],)
        )
        if clash is not None:
            raise HTTPException(
                status_code=409,
                detail=f"public_id {changes['public_id']} is already in use",
            )
    assignments = ", ".join(f"{field} = ?" for field in changes)
    params = [_service_db_value(field, value) for field, value in changes.items()]
    try:
        async with db.transaction() as conn:
            await conn.execute(
                f"UPDATE services SET {assignments} WHERE code = ?", (*params, code)
            )
            await audit_record(
                conn,
                actor=_actor(admin),
                action="service.update",
                entity_type="service",
                entity_id=code,
                before={field: existing[field] for field in changes},
                after={
                    field: _service_db_value(field, value)
                    for field, value in changes.items()
                },
                ip=_client_ip(request),
            )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=409, detail="that change collides with an existing service"
        ) from exc
    return _service_payload(await _service_row(request, code))


@router.post("/services/bulk")
async def bulk_services(
    payload: BulkServiceRequest,
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Enable, disable or re-markup a set of services in one transaction."""
    db = request.app.state.db
    codes = list(dict.fromkeys(payload.codes))
    placeholders = ",".join("?" for _ in codes)
    async with db.transaction() as conn:
        async with conn.execute(
            f"SELECT * FROM services WHERE code IN ({placeholders})", codes
        ) as cur:
            rows = {row["code"]: row for row in await cur.fetchall()}
        unknown = [code for code in codes if code not in rows]
        if unknown:
            raise HTTPException(
                status_code=404,
                detail=f"unknown service codes: {', '.join(unknown)}",
            )
        updated = 0
        for code in codes:
            row = rows[code]
            if payload.action == "set_markup":
                assert payload.markup_bps is not None
                new_price = ceil_div(
                    int(row["cost_per_1000_cents"]) * (10000 + payload.markup_bps),
                    10000,
                )
                await conn.execute(
                    "UPDATE services SET price_per_1000_cents = ? WHERE code = ?",
                    (new_price, code),
                )
                before = {"price_per_1000_cents": int(row["price_per_1000_cents"])}
                after = {"price_per_1000_cents": new_price}
            else:
                enabled = 1 if payload.action == "enable" else 0
                await conn.execute(
                    "UPDATE services SET enabled = ? WHERE code = ?", (enabled, code)
                )
                before = {"enabled": bool(row["enabled"])}
                after = {"enabled": bool(enabled)}
            updated += 1
            await audit_record(
                conn,
                actor=_actor(admin),
                action=f"service.bulk_{payload.action}",
                entity_type="service",
                entity_id=code,
                before=before,
                after=after,
                ip=_client_ip(request),
            )
    return {
        "action": payload.action,
        "markup_bps": payload.markup_bps,
        "updated": updated,
        "codes": codes,
    }


# --------------------------------------------------------------------------- #
# Categories
# --------------------------------------------------------------------------- #
@router.get("/categories")
async def list_admin_categories(request: Request) -> list[dict[str, Any]]:
    """Every category with the number of services attached."""
    rows = await request.app.state.db.fetchall(
        "SELECT c.*, (SELECT COUNT(*) FROM services s WHERE s.category_id = c.id)"
        " AS service_count FROM categories c ORDER BY c.platform, c.sort_order, c.name"
    )
    return [_category_payload(row) for row in rows]


@router.post("/categories", status_code=201)
async def create_category(
    payload: CategoryCreateRequest,
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    db = request.app.state.db
    try:
        async with db.transaction() as conn:
            cursor = await conn.execute(
                "INSERT INTO categories (platform, name, sort_order, enabled, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    payload.platform.value,
                    payload.name,
                    payload.sort_order,
                    int(payload.enabled),
                    iso(),
                ),
            )
            category_id = int(cursor.lastrowid or 0)
            await audit_record(
                conn,
                actor=_actor(admin),
                action="category.create",
                entity_type="category",
                entity_id=category_id,
                after={
                    "platform": payload.platform.value,
                    "name": payload.name,
                    "enabled": payload.enabled,
                },
                ip=_client_ip(request),
            )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail="a category with that platform and name already exists",
        ) from exc
    row = await db.fetchone(
        "SELECT c.*, (SELECT COUNT(*) FROM services s WHERE s.category_id = c.id)"
        " AS service_count FROM categories c WHERE c.id = ?",
        (category_id,),
    )
    return _category_payload(row)


@router.patch("/categories/{category_id}")
async def patch_category(
    category_id: int,
    payload: CategoryPatchRequest,
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    db = request.app.state.db
    existing = await db.fetchone("SELECT * FROM categories WHERE id = ?", (category_id,))
    if existing is None:
        raise HTTPException(status_code=404, detail="category not found")
    changes = {
        field: value
        for field, value in payload.model_dump(exclude_unset=True).items()
        if value is not None
    }
    if not changes:
        return _category_payload(existing)
    db_values = {
        field: (_service_db_value(field, value) if field == "platform" else
                int(bool(value)) if field == "enabled" else value)
        for field, value in changes.items()
    }
    assignments = ", ".join(f"{field} = ?" for field in db_values)
    try:
        async with db.transaction() as conn:
            await conn.execute(
                f"UPDATE categories SET {assignments} WHERE id = ?",
                (*db_values.values(), category_id),
            )
            await audit_record(
                conn,
                actor=_actor(admin),
                action="category.update",
                entity_type="category",
                entity_id=category_id,
                before={field: existing[field] for field in db_values},
                after=db_values,
                ip=_client_ip(request),
            )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail="a category with that platform and name already exists",
        ) from exc
    row = await db.fetchone(
        "SELECT c.*, (SELECT COUNT(*) FROM services s WHERE s.category_id = c.id)"
        " AS service_count FROM categories c WHERE c.id = ?",
        (category_id,),
    )
    return _category_payload(row)


# --------------------------------------------------------------------------- #
# Price rules
# --------------------------------------------------------------------------- #
@router.get("/price-rules")
async def list_admin_price_rules(request: Request) -> list[dict[str, Any]]:
    """Every price rule, enabled or not, in creation order."""
    rows = await request.app.state.db.fetchall("SELECT * FROM price_rules ORDER BY id")
    return [_price_rule_payload(row) for row in rows]


@router.post("/price-rules", status_code=201)
async def create_price_rule(
    payload: PriceRuleCreateRequest,
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    db = request.app.state.db
    if payload.service_code is not None and await db.get_service(payload.service_code) is None:
        raise HTTPException(
            status_code=422, detail=f"unknown service {payload.service_code}"
        )
    async with db.transaction() as conn:
        cursor = await conn.execute(
            "INSERT INTO price_rules (service_code, role, min_quantity, discount_bps,"
            " enabled, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                payload.service_code,
                payload.role.value if payload.role is not None else None,
                payload.min_quantity,
                payload.discount_bps,
                int(payload.enabled),
                iso(),
            ),
        )
        rule_id = int(cursor.lastrowid or 0)
        await audit_record(
            conn,
            actor=_actor(admin),
            action="price_rule.create",
            entity_type="price_rule",
            entity_id=rule_id,
            after={
                "service_code": payload.service_code,
                "role": payload.role.value if payload.role is not None else None,
                "min_quantity": payload.min_quantity,
                "discount_bps": payload.discount_bps,
                "enabled": payload.enabled,
            },
            ip=_client_ip(request),
        )
    row = await db.fetchone("SELECT * FROM price_rules WHERE id = ?", (rule_id,))
    return _price_rule_payload(row)


@router.patch("/price-rules/{rule_id}")
async def patch_price_rule(
    rule_id: int,
    payload: PriceRulePatchRequest,
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Edit a rule, or just flip ``enabled``."""
    db = request.app.state.db
    existing = await db.fetchone("SELECT * FROM price_rules WHERE id = ?", (rule_id,))
    if existing is None:
        raise HTTPException(status_code=404, detail="price rule not found")
    changes = payload.model_dump(exclude_unset=True)
    if "service_code" in changes and changes["service_code"] is not None:
        if await db.get_service(changes["service_code"]) is None:
            raise HTTPException(
                status_code=422, detail=f"unknown service {changes['service_code']}"
            )
    if not changes:
        return _price_rule_payload(existing)
    db_values: dict[str, Any] = {}
    for field, value in changes.items():
        if field == "role":
            db_values[field] = value.value if value is not None else None
        elif field in {"service_code", "enabled"}:
            db_values[field] = (
                int(bool(value)) if field == "enabled" else value
            )
        elif value is not None:
            db_values[field] = value
    if not db_values:
        return _price_rule_payload(existing)
    assignments = ", ".join(f"{field} = ?" for field in db_values)
    async with db.transaction() as conn:
        await conn.execute(
            f"UPDATE price_rules SET {assignments} WHERE id = ?",
            (*db_values.values(), rule_id),
        )
        await audit_record(
            conn,
            actor=_actor(admin),
            action="price_rule.update",
            entity_type="price_rule",
            entity_id=rule_id,
            before={field: existing[field] for field in db_values},
            after=db_values,
            ip=_client_ip(request),
        )
    row = await db.fetchone("SELECT * FROM price_rules WHERE id = ?", (rule_id,))
    return _price_rule_payload(row)


# --------------------------------------------------------------------------- #
# Orders
# --------------------------------------------------------------------------- #
@router.get("/orders")
async def list_admin_orders(
    request: Request,
    order_status: OrderStatus | None = Query(default=None, alias="status"),
    user: str | None = Query(default=None, max_length=MAX_SEARCH_CHARS),
    service: str | None = Query(default=None, max_length=MAX_SEARCH_CHARS),
    search: str | None = Query(default=None, max_length=MAX_SEARCH_CHARS),
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """Cross-customer order list: ``{orders, total}`` with owner/time filters.

    ``user`` matches username, email or user public id, case-insensitive and
    partial. ``search`` matches the order id with or without ``#`` (prefix),
    the service name, the provider reference, the target and the owner.
    """
    clauses: list[str] = []
    params: list[Any] = []
    if order_status is not None:
        clauses.append("o.status = ?")
        params.append(order_status.value)
    term = _clean_term(user)
    if term:
        clauses.append(_user_filter_clause("u"))
        params.extend(_user_filter_params(term))
    service_term = _clean_term(service)
    if service_term:
        clauses.append("o.service_code = ?")
        params.append(service_term)
    text = _clean_term(search)
    if text:
        parts: list[str] = []
        search_params: list[Any] = []
        order_id = _order_id_query(text)
        if order_id:
            parts.append("o.public_id LIKE ? ESCAPE '\\'")
            search_params.append(_like(order_id, prefix=True))
        parts.append("s.name LIKE ? ESCAPE '\\'")
        search_params.append(_like(text))
        parts.append("o.service_code LIKE ? ESCAPE '\\'")
        search_params.append(_like(text))
        parts.append("o.provider_ref LIKE ? ESCAPE '\\'")
        search_params.append(_like(text))
        parts.append("o.target_url LIKE ? ESCAPE '\\'")
        search_params.append(_like(text))
        parts.append("o.target_id LIKE ? ESCAPE '\\'")
        search_params.append(_like(text))
        parts.append("o.external_ref LIKE ? ESCAPE '\\'")
        search_params.append(_like(text))
        parts.append(_user_filter_clause("u"))
        search_params.extend(_user_filter_params(text))
        clauses.append("(" + " OR ".join(parts) + ")")
        params.extend(search_params)
    if from_:
        clauses.append("o.created_at >= ?")
        params.append(from_)
    if to:
        clauses.append("o.created_at <= ?")
        params.append(to)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    count = await request.app.state.db.fetchone(
        "SELECT COUNT(*) AS n FROM orders o"
        " LEFT JOIN users u ON u.id = o.user_id"
        " LEFT JOIN services s ON s.code = o.service_code"
        f"{where}",
        params,
    )
    total = int(count["n"]) if count is not None else 0
    order_by = "o.id DESC"
    order_params: list[Any] = []
    if text:
        # Every search term is checked against the id explicitly: when it is an
        # id (with or without ``#``) the exact match comes first. For a service
        # or username search the CASE is constant and changes nothing.
        order_by = (
            "CASE WHEN lower(o.public_id) = lower(?) THEN 0 ELSE 1 END,"
            " o.id DESC"
        )
        order_params.append(_order_id_query(text))
    rows = await request.app.state.db.fetchall(
        f"{_ORDER_WITH_USER}{where} ORDER BY {order_by} LIMIT ? OFFSET ?",
        [*params, *order_params, limit, offset],
    )
    return {"orders": [_order_payload(row) for row in rows], "total": total}


@router.get("/orders/{public_id}")
async def get_admin_order(public_id: str, request: Request) -> dict[str, Any]:
    """One order with the same fields as a list row."""
    return _order_payload(await _order_row(request, public_id))


@router.post("/orders/{public_id}/cancel")
async def admin_cancel_order(
    public_id: str,
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Cancel a pending/awaiting order and refund the unspent charge."""
    queue = request.app.state.queue
    order = await queue.get_by_public_id(public_id)
    if order is None:
        raise HTTPException(status_code=404, detail="order not found")
    cancelled = await queue.cancel(
        order.id, reason=f"cancelled by admin {_actor_label(admin)}", actor=_actor(admin)
    )
    if not cancelled:
        raise HTTPException(
            status_code=409,
            detail=f"order in status {order.status.value} cannot be cancelled",
        )
    return _order_payload(await _order_row(request, public_id))


@router.post("/orders/{public_id}/complete")
async def admin_complete_order(
    public_id: str,
    request: Request,
    provider_ref: str | None = None,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Confirm delivery of an order that is still open."""
    queue = request.app.state.queue
    order = await queue.get_by_public_id(public_id)
    if order is None:
        raise HTTPException(status_code=404, detail="order not found")
    if order.status not in (
        OrderStatus.PENDING,
        OrderStatus.IN_PROGRESS,
        OrderStatus.AWAITING,
    ):
        raise HTTPException(
            status_code=409,
            detail=f"order in status {order.status.value} cannot be completed",
        )
    try:
        await queue.complete(
            order.id,
            provider_ref=provider_ref,
            note=f"completed by admin {_actor_label(admin)}",
            actor=_actor(admin),
        )
    except KeyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _order_payload(await _order_row(request, public_id))


@router.post("/orders/{public_id}/partial")
async def admin_partial_order(
    public_id: str,
    payload: OrderPartialRequest,
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Record a partial delivery and refund the undelivered share."""
    queue = request.app.state.queue
    order = await queue.get_by_public_id(public_id)
    if order is None:
        raise HTTPException(status_code=404, detail="order not found")
    if payload.delivered_quantity > order.quantity:
        raise HTTPException(
            status_code=422,
            detail=(
                f"delivered_quantity cannot exceed the ordered quantity "
                f"({order.quantity})"
            ),
        )
    try:
        await queue.mark_partial(
            order.id, payload.delivered_quantity, actor=_actor(admin)
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _order_payload(await _order_row(request, public_id))


@router.post("/orders/{public_id}/resend")
async def admin_resend_order(
    public_id: str,
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Requeue a failed/dead-letter order that has not been refunded yet."""
    db = request.app.state.db
    queue = request.app.state.queue
    order = await queue.get_by_public_id(public_id)
    if order is None:
        raise HTTPException(status_code=404, detail="order not found")
    if order.refunded_cents > 0:
        raise HTTPException(
            status_code=409,
            detail=(
                f"order was already refunded ({order.refunded_cents} cents); "
                "resend would deliver it for free"
            ),
        )
    if order.status not in (OrderStatus.FAILED, OrderStatus.DEAD_LETTER):
        raise HTTPException(
            status_code=409,
            detail=f"only failed or dead_letter orders can be resent (got {order.status.value})",
        )
    requeued = await queue.requeue_failed(
        order.id, reason=f"resent by admin {_actor_label(admin)}", actor=_actor(admin)
    )
    if not requeued:
        raise HTTPException(status_code=409, detail="order can no longer be resent")
    return _order_payload(await _order_row(request, public_id))


# --------------------------------------------------------------------------- #
# Refill requests
# --------------------------------------------------------------------------- #
@router.get("/refills")
async def list_admin_refills(
    request: Request,
    refill_status: Literal["pending", "done", "rejected"] | None = Query(
        default=None, alias="status"
    ),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[dict[str, Any]]:
    """Refill requests, newest first, optionally filtered by status."""
    clauses: list[str] = []
    params: list[Any] = []
    if refill_status is not None:
        clauses.append("r.status = ?")
        params.append(refill_status)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    params.extend([limit, offset])
    rows = await request.app.state.db.fetchall(
        f"{_REFILL_WITH_ORDER}{where} ORDER BY r.id DESC LIMIT ? OFFSET ?", params
    )
    return [_refill_payload(row) for row in rows]


async def _decide_refill(
    request: Request,
    refill_id: int,
    new_status: Literal["done", "rejected"],
    note: str | None,
    admin: User | None,
) -> dict[str, Any]:
    db = request.app.state.db
    async with db.transaction() as conn:
        async with conn.execute(
            "SELECT * FROM refill_requests WHERE id = ?", (refill_id,)
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="refill request not found")
        if row["status"] != "pending":
            raise HTTPException(
                status_code=409, detail=f"refill request is already {row['status']}"
            )
        cursor = await conn.execute(
            "UPDATE refill_requests SET status = ?, decided_at = ?,"
            " note = COALESCE(?, note) WHERE id = ? AND status = 'pending'",
            (new_status, iso(), note, refill_id),
        )
        if (cursor.rowcount or 0) == 0:
            raise HTTPException(
                status_code=409, detail="refill request is no longer pending"
            )
        after: dict[str, Any] = {"status": new_status}
        if note is not None:
            after["note"] = note
        await audit_record(
            conn,
            actor=_actor(admin),
            action=f"refill.{new_status}",
            entity_type="refill",
            entity_id=refill_id,
            before={"status": "pending"},
            after=after,
            ip=_client_ip(request),
        )
    decided = await db.fetchone(
        f"{_REFILL_WITH_ORDER} WHERE r.id = ?", (refill_id,)
    )
    return _refill_payload(decided)


@router.post("/refills/{refill_id}/done")
async def mark_refill_done(
    refill_id: int,
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Close a refill request as delivered."""
    return await _decide_refill(request, refill_id, "done", None, admin)


@router.post("/refills/{refill_id}/reject")
async def reject_refill(
    refill_id: int,
    payload: NoteRequest,
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Close a refill request as rejected, with an operator note."""
    return await _decide_refill(request, refill_id, "rejected", payload.note, admin)
