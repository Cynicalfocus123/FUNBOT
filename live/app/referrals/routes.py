"""Referral HTTP surface: the customer dashboard and the admin ledger."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from ..auth.accounts import unique_referral_code
from ..auth.deps import get_current_user, require_admin_access
from ..db import Database
from ..models import CommissionStatus, User
from ..util import iso
from . import PayoutTooSmall, withdraw_available

router = APIRouter(prefix="/me", tags=["referrals"])
admin_router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    dependencies=[Depends(require_admin_access)],
)

#: Newest commissions shown on the customer dashboard.
RECENT_LIMIT = 50


def _share_link(code: str) -> str:
    return f"/auth.html?mode=signup&ref={code}"


def _commission_payload(row: Any) -> dict[str, Any]:
    """Customer view: the referred username only, never the e-mail/account id."""
    return {
        "id": row["id"],
        "order_id": row["order_public_id"],
        "amount_cents": int(row["amount_cents"]),
        "status": row["status"],
        "available_at": row["available_at"],
        "created_at": row["created_at"],
        "paid_at": row["paid_at"],
        "referred_username": row["referred_username"],
    }


async def _ensure_referral_code(db: Database, user: User) -> str:
    """Return the account's referral code, minting one for legacy accounts."""
    if user.referral_code:
        return user.referral_code
    async with db.transaction() as conn:
        code = await unique_referral_code(conn)
        await conn.execute(
            "UPDATE users SET referral_code = ?, updated_at = ? WHERE id = ?",
            (code, iso(), user.id),
        )
    return code


@router.get("/referrals")
async def my_referrals(
    request: Request, user: User = Depends(get_current_user)
) -> dict[str, Any]:
    """Referral code, share link, totals and the last 50 commissions."""
    db: Database = request.app.state.db
    code = await _ensure_referral_code(db, user)

    referred = await db.fetchone(
        "SELECT COUNT(*) AS n FROM users WHERE referred_by = ?", (user.id,)
    )
    totals: dict[str, int] = {
        "held_cents": 0,
        "available_cents": 0,
        "paid_cents": 0,
        "reversed_cents": 0,
    }
    rows = await db.fetchall(
        "SELECT status, COALESCE(SUM(amount_cents), 0) AS total"
        " FROM referral_commissions WHERE referrer_id = ? GROUP BY status",
        (user.id,),
    )
    for row in rows:
        key = f"{row['status']}_cents"
        if key in totals:
            totals[key] = int(row["total"])

    commissions = await db.fetchall(
        "SELECT c.*, o.public_id AS order_public_id, u.username AS referred_username"
        " FROM referral_commissions c"
        " JOIN users u ON u.id = c.referred_user_id"
        " LEFT JOIN orders o ON o.id = c.order_id"
        " WHERE c.referrer_id = ? ORDER BY c.id DESC LIMIT ?",
        (user.id, RECENT_LIMIT),
    )
    return {
        "referral_code": code,
        "share_link": _share_link(code),
        "referred_users": int(referred["n"]) if referred is not None else 0,
        "totals": totals,
        "commissions": [_commission_payload(row) for row in commissions],
    }


@router.post("/referrals/withdraw")
async def withdraw_referrals(
    request: Request, user: User = Depends(get_current_user)
) -> dict[str, Any]:
    """Move every available commission into the wallet, once they clear the minimum."""
    db: Database = request.app.state.db
    settings = request.app.state.settings
    try:
        return await withdraw_available(db, user.id, settings)
    except PayoutTooSmall as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@admin_router.get("/referrals")
async def list_referrals(
    request: Request,
    referrer: str | None = None,
    commission_status: CommissionStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[dict[str, Any]]:
    """Cross-account commission ledger, filterable by referrer and status."""
    clauses: list[str] = []
    params: list[Any] = []
    term = (referrer or "").strip()
    if term:
        clauses.append("(r.username = ? OR r.public_id = ?)")
        params.extend([term, term])
    if commission_status is not None:
        clauses.append("c.status = ?")
        params.append(commission_status.value)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    params.extend([limit, offset])
    rows = await request.app.state.db.fetchall(
        "SELECT c.*, r.username AS referrer_username,"
        " r.public_id AS referrer_public_id, u.username AS referred_username,"
        " o.public_id AS order_public_id"
        " FROM referral_commissions c"
        " JOIN users r ON r.id = c.referrer_id"
        " JOIN users u ON u.id = c.referred_user_id"
        " LEFT JOIN orders o ON o.id = c.order_id"
        f"{where} ORDER BY c.id DESC LIMIT ? OFFSET ?",
        params,
    )
    return [
        {
            "id": row["id"],
            "referrer_username": row["referrer_username"],
            "referrer_public_id": row["referrer_public_id"],
            "referred_username": row["referred_username"],
            "order_id": row["order_public_id"],
            "amount_cents": int(row["amount_cents"]),
            "status": row["status"],
            "available_at": row["available_at"],
            "created_at": row["created_at"],
            "paid_at": row["paid_at"],
        }
        for row in rows
    ]
