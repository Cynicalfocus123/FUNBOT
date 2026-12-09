"""Wallet: the single place that changes ``users.balance_cents``.

Every balance change goes through :func:`apply`, which adjusts the balance and
inserts the matching ``wallet_transactions`` journal row inside the caller's
database transaction. Money is always integer cents.
"""

from __future__ import annotations

import aiosqlite

from .audit import Actor, record as audit_record
from .models import WalletKind
from .util import iso


class InsufficientFunds(Exception):
    """A debit would take the balance below zero.

    Carries the current balance so the API can explain the refusal.
    """

    def __init__(self, balance_cents: int, amount_cents: int) -> None:
        required = -amount_cents if amount_cents < 0 else amount_cents
        super().__init__(
            f"insufficient funds: balance {balance_cents} cents, required {required} cents"
        )
        self.balance_cents = balance_cents
        self.amount_cents = amount_cents


def ceil_div(numerator: int, denominator: int) -> int:
    """Integer ceiling division, never touching floats."""
    if denominator <= 0:
        raise ValueError("denominator must be positive")
    return -(-numerator // denominator)


def order_charge_cents(price_per_1000_cents: int, quantity: int) -> int:
    """Price for ``quantity`` units sold per 1000, rounded up to the cent."""
    return ceil_div(price_per_1000_cents * quantity, 1000)


async def apply(
    conn: aiosqlite.Connection,
    user_id: int,
    amount_cents: int,
    kind: WalletKind | str,
    *,
    order_id: int | None = None,
    note: str | None = None,
    created_by: int | None = None,
) -> int:
    """Adjust ``user_id``'s balance and journal it; returns the new balance.

    Must run inside the caller's transaction so the balance change and its
    journal row commit (or roll back) together. A debit that would make the
    balance negative raises :class:`InsufficientFunds` and changes nothing.
    """
    async with conn.execute(
        "SELECT balance_cents FROM users WHERE id = ?", (user_id,)
    ) as cur:
        existing = await cur.fetchone()
    before_balance = int(existing["balance_cents"]) if existing is not None else 0

    cursor = await conn.execute(
        "UPDATE users SET balance_cents = balance_cents + ?"
        " WHERE id = ? AND balance_cents + ? >= 0",
        (amount_cents, user_id, amount_cents),
    )
    if (cursor.rowcount or 0) == 0:
        raise InsufficientFunds(before_balance, amount_cents)

    async with conn.execute(
        "SELECT balance_cents FROM users WHERE id = ?", (user_id,)
    ) as cur:
        row = await cur.fetchone()
    balance_after = int(row["balance_cents"])

    kind_value = kind.value if isinstance(kind, WalletKind) else str(kind)
    insert = await conn.execute(
        "INSERT INTO wallet_transactions (user_id, kind, amount_cents,"
        " balance_after_cents, order_id, note, created_by, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            user_id,
            kind_value,
            int(amount_cents),
            balance_after,
            order_id,
            note,
            created_by,
            iso(),
        ),
    )

    actor: Actor | None = None
    if created_by is not None:
        async with conn.execute(
            "SELECT username FROM users WHERE id = ?", (created_by,)
        ) as cur:
            admin = await cur.fetchone()
        actor = Actor(
            created_by,
            admin["username"] if admin is not None else f"user:{created_by}",
        )
    await audit_record(
        conn,
        actor=actor,
        action=f"wallet.{kind_value}",
        entity_type="user",
        entity_id=user_id,
        before={"balance_cents": before_balance},
        after={
            "balance_cents": balance_after,
            "amount_cents": int(amount_cents),
            "kind": kind_value,
            "order_id": order_id,
            "wallet_transaction_id": insert.lastrowid,
        },
    )
    return balance_after
