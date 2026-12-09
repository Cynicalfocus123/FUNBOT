"""Account creation helpers shared by the auth routes and the admin CLI."""

from __future__ import annotations

import secrets

import aiosqlite

from ..models import Role, UserStatus
from ..util import iso

# Ambiguous characters (I, O, 0, 1) are left out so codes can be read aloud.
_REFERRAL_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_REFERRAL_LENGTH = 8
_PUBLIC_ID_BYTES = 16


def new_public_id() -> str:
    """URL-safe identifier exposed to clients instead of the integer id."""
    return secrets.token_urlsafe(_PUBLIC_ID_BYTES)


def new_referral_code() -> str:
    """Eight upper-case characters from the unambiguous alphabet."""
    return "".join(secrets.choice(_REFERRAL_ALPHABET) for _ in range(_REFERRAL_LENGTH))


async def unique_public_id(conn: aiosqlite.Connection) -> str:
    """Generate a ``public_id`` that is not already in ``users``."""
    while True:
        candidate = new_public_id()
        async with conn.execute(
            "SELECT 1 FROM users WHERE public_id = ?", (candidate,)
        ) as cur:
            if await cur.fetchone() is None:
                return candidate


async def unique_referral_code(conn: aiosqlite.Connection) -> str:
    """Generate an 8-character ``referral_code`` that is not already in use."""
    while True:
        candidate = new_referral_code()
        async with conn.execute(
            "SELECT 1 FROM users WHERE referral_code = ?", (candidate,)
        ) as cur:
            if await cur.fetchone() is None:
                return candidate


async def create_user(
    conn: aiosqlite.Connection,
    *,
    username: str,
    email: str,
    password_hash: str,
    role: Role = Role.CUSTOMER,
    referred_by: int | None = None,
) -> int:
    """Insert one user and return its integer id.

    The caller owns the transaction (``Database.transaction()``), so account
    creation commits atomically with any follow-up write.
    """
    now = iso()
    public_id = await unique_public_id(conn)
    referral_code = await unique_referral_code(conn)
    cur = await conn.execute(
        "INSERT INTO users (public_id, username, email, password_hash, role, status,"
        " balance_cents, referral_code, referred_by, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)",
        (
            public_id,
            username,
            email,
            password_hash,
            role.value,
            UserStatus.ACTIVE.value,
            referral_code,
            referred_by,
            now,
            now,
        ),
    )
    return cur.lastrowid or 0
