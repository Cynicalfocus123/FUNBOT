"""Referral / affiliate commissions.

One commission row exists per order (the ``UNIQUE order_id`` enforces it). It is
created inside the same transaction as the order status change, held for
``SMM_REFERRAL_HOLD_DAYS``, then released to ``available`` by the scheduler. A
withdrawal moves every available commission (minus any carried negative
adjustment) into the referrer's wallet exactly once.

When a commission that was already paid out is reversed, the debt is recorded in
``referral_adjustments`` and carried forward to the next withdrawal; a wallet is
never driven negative.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import aiosqlite

from ..config import Settings
from ..db import Database
from ..models import CommissionStatus, WalletKind
from ..util import iso, parse_iso, utc_now
from ..wallet import apply as wallet_apply

#: Order statuses that earn a commission.
_EARNING_STATUSES = ("completed", "partial")


class PayoutTooSmall(Exception):
    """The withdrawable balance is below ``SMM_REFERRAL_MIN_PAYOUT_CENTS``."""

    def __init__(
        self, gross_cents: int, adjustment_cents: int, net_cents: int, minimum_cents: int
    ) -> None:
        if gross_cents <= 0:
            message = "no available referral commissions"
        else:
            message = (
                f"withdrawable referral balance {net_cents} cents is below the "
                f"minimum payout of {minimum_cents} cents"
            )
        super().__init__(message)
        self.gross_cents = gross_cents
        self.adjustment_cents = adjustment_cents
        self.net_cents = net_cents
        self.minimum_cents = minimum_cents


def commission_amount(
    charge_cents: int, refunded_cents: int, commission_bps: int
) -> int:
    """Floor of the net charge times the commission rate; pure integer maths."""
    net = max(0, int(charge_cents) - int(refunded_cents))
    rate = max(0, int(commission_bps))
    return net * rate // 10000


async def create_commission_for_order(
    conn: aiosqlite.Connection,
    order_id: int,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> int | None:
    """Create the held commission for a completed/partial order, if any.

    Returns the new commission id, or ``None`` when the order earns nothing
    (no owner, no referrer, self-referral, zero amount, already commissioned or
    not in an earning status).
    """
    async with conn.execute(
        "SELECT user_id, charge_cents, refunded_cents, status FROM orders WHERE id = ?",
        (order_id,),
    ) as cur:
        order = await cur.fetchone()
    if order is None or order["user_id"] is None:
        return None
    if order["status"] not in _EARNING_STATUSES:
        return None

    async with conn.execute(
        "SELECT referred_by FROM users WHERE id = ?", (int(order["user_id"]),)
    ) as cur:
        owner = await cur.fetchone()
    if owner is None or owner["referred_by"] is None:
        return None
    referrer_id = int(owner["referred_by"])
    if referrer_id == int(order["user_id"]):
        # A user never earns from their own orders.
        return None

    amount = commission_amount(
        int(order["charge_cents"]),
        int(order["refunded_cents"]),
        settings.referral_commission_bps,
    )
    if amount <= 0:
        return None

    moment = now or utc_now()
    available_at = iso(moment + timedelta(days=settings.referral_hold_days))
    cursor = await conn.execute(
        "INSERT OR IGNORE INTO referral_commissions (referrer_id, referred_user_id,"
        " order_id, amount_cents, status, available_at, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            referrer_id,
            int(order["user_id"]),
            order_id,
            amount,
            CommissionStatus.HELD.value,
            available_at,
            iso(moment),
        ),
    )
    if (cursor.rowcount or 0) == 0:
        return None
    return int(cursor.lastrowid or 0)


async def reverse_commission_for_refund(
    conn: aiosqlite.Connection,
    order_id: int,
    *,
    now: datetime | None = None,
    reason: str = "order refunded after commission",
) -> bool:
    """Reverse a commission after a refund.

    ``held``/``available`` commissions become ``reversed``. A ``paid`` one gets
    a negative ``referral_adjustments`` row that the next payout absorbs.
    """
    async with conn.execute(
        "SELECT * FROM referral_commissions WHERE order_id = ?", (order_id,)
    ) as cur:
        commission = await cur.fetchone()
    if commission is None:
        return False
    status = commission["status"]
    if status == CommissionStatus.REVERSED.value:
        return False

    if status in (CommissionStatus.HELD.value, CommissionStatus.AVAILABLE.value):
        await conn.execute(
            "UPDATE referral_commissions SET status = ? WHERE id = ?",
            (CommissionStatus.REVERSED.value, int(commission["id"])),
        )
        return True

    if status == CommissionStatus.PAID.value:
        cursor = await conn.execute(
            "INSERT OR IGNORE INTO referral_adjustments (referrer_id, commission_id,"
            " amount_cents, reason, settled_at, created_at) VALUES (?, ?, ?, ?, NULL, ?)",
            (
                int(commission["referrer_id"]),
                int(commission["id"]),
                -abs(int(commission["amount_cents"])),
                reason,
                iso(now or utc_now()),
            ),
        )
        return (cursor.rowcount or 0) > 0
    return False


async def release_due_commissions(
    db: Database, *, now: datetime | None = None
) -> int:
    """Move every held commission whose hold has elapsed to ``available``."""
    cutoff = iso(now or utc_now())
    async with db.transaction() as conn:
        cursor = await conn.execute(
            "UPDATE referral_commissions SET status = ?"
            " WHERE status = ? AND available_at <= ?",
            (
                CommissionStatus.AVAILABLE.value,
                CommissionStatus.HELD.value,
                cutoff,
            ),
        )
        return cursor.rowcount or 0


async def withdraw_available(
    db: Database, user_id: int, settings: Settings, *, now: datetime | None = None
) -> dict[str, Any]:
    """Move all available commissions into the wallet in one transaction.

    Marks the commissions ``paid`` and settles the carried negative
    adjustments. Raises :class:`PayoutTooSmall` when the net amount is below
    ``SMM_REFERRAL_MIN_PAYOUT_CENTS``; nothing moves in that case.
    """
    moment = now or utc_now()
    async with db.transaction() as conn:
        async with conn.execute(
            "SELECT * FROM referral_commissions WHERE referrer_id = ? AND status = ?"
            " ORDER BY id",
            (user_id, CommissionStatus.AVAILABLE.value),
        ) as cur:
            commissions = await cur.fetchall()
        gross = sum(int(row["amount_cents"]) for row in commissions)
        async with conn.execute(
            "SELECT * FROM referral_adjustments WHERE referrer_id = ?"
            " AND settled_at IS NULL ORDER BY id",
            (user_id,),
        ) as cur:
            adjustments = await cur.fetchall()
        adjustment_total = sum(int(row["amount_cents"]) for row in adjustments)

        minimum = int(settings.referral_min_payout_cents)
        net = gross + adjustment_total
        if not commissions or net < minimum:
            raise PayoutTooSmall(gross, adjustment_total, net, minimum)

        updated = await conn.execute(
            "UPDATE referral_commissions SET status = ?, paid_at = ?"
            " WHERE referrer_id = ? AND status = ?",
            (
                CommissionStatus.PAID.value,
                iso(moment),
                user_id,
                CommissionStatus.AVAILABLE.value,
            ),
        )
        if (updated.rowcount or 0) != len(commissions):
            # BEGIN IMMEDIATE makes this impossible unless the data was changed
            # behind our back; refusing is safer than paying twice.
            raise RuntimeError("referral commissions changed during withdrawal")
        for adjustment in adjustments:
            await conn.execute(
                "UPDATE referral_adjustments SET settled_at = ? WHERE id = ?",
                (iso(moment), int(adjustment["id"])),
            )

        balance_after = await wallet_apply(
            conn,
            user_id,
            net,
            WalletKind.REFERRAL_COMMISSION,
            note=f"referral payout: {len(commissions)} commission(s)",
        )
        return {
            "paid_cents": net,
            "gross_cents": gross,
            "adjustment_cents": adjustment_total,
            "commission_count": len(commissions),
            "balance_after_cents": balance_after,
        }


async def signup_referral_allowed(
    conn: aiosqlite.Connection,
    referrer_id: int,
    signup_ip: str | None,
    *,
    now: datetime | None = None,
) -> bool:
    """Abuse guard: ignore a referral from the referrer's own recent IP.

    A signup from the same address the referrer logged in from within the last
    24 hours is treated as self-referral and dropped (the caller audits it).
    Missing IP information (legacy rows) does not block a legitimate referral.
    """
    if not signup_ip:
        return True
    async with conn.execute(
        "SELECT last_login_at FROM users WHERE id = ?", (referrer_id,)
    ) as cur:
        row = await cur.fetchone()
    if row is None or row["last_login_at"] is None:
        return True
    try:
        last_login = parse_iso(row["last_login_at"])
    except (TypeError, ValueError):
        return True
    moment = now or utc_now()
    if moment - last_login > timedelta(hours=24):
        return True
    async with conn.execute(
        "SELECT ip FROM sessions WHERE user_id = ? AND ip IS NOT NULL"
        " ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (referrer_id,),
    ) as cur:
        session = await cur.fetchone()
    if session is not None and session["ip"] == signup_ip:
        return False
    return True
