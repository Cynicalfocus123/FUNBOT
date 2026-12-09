"""Session tokens persisted as SHA-256 hashes.

Only the hash is written to ``sessions.token_hash``; the raw token goes to the
caller and, for browsers, into the ``smm_session`` cookie.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta
from typing import Any

from ..audit import record as audit_record
from ..config import Settings
from ..db import Database
from ..util import iso, parse_iso, utc_now

#: Browser cookie name. Also used by the dependencies and the logout route.
SESSION_COOKIE = "smm_session"


def hash_token(token: str) -> str:
    """SHA-256 hex digest of a raw token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def create_session(
    db: Database,
    user_id: int,
    *,
    settings: Settings,
    ip: str | None = None,
    user_agent: str | None = None,
) -> str:
    """Insert a session row and return the raw bearer token."""
    token = secrets.token_urlsafe(32)
    created_at = iso()
    expires_at = iso(utc_now() + timedelta(hours=settings.session_ttl_hours))
    async with db.transaction() as conn:
        await conn.execute(
            "INSERT INTO sessions (token_hash, user_id, created_at, expires_at, ip, user_agent)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (hash_token(token), user_id, created_at, expires_at, ip, user_agent),
        )
    return token


async def lookup_session(db: Database, token: str) -> int | None:
    """Return the user id for a live token; expired sessions are ignored."""
    row = await db.fetchone(
        "SELECT user_id, expires_at FROM sessions WHERE token_hash = ?",
        (hash_token(token),),
    )
    if row is None:
        return None
    if parse_iso(row["expires_at"]) <= utc_now():
        return None
    return row["user_id"]


async def delete_session(
    db: Database,
    token: str,
    *,
    actor: Any = None,
    ip: str | None = None,
) -> None:
    """Delete exactly one session (logout).

    When ``actor`` is given the deletion is audited inside the same
    transaction, so ``user.logout`` cannot be recorded without the delete.
    """
    token_hash = hash_token(token)
    async with db.transaction() as conn:
        async with conn.execute(
            "SELECT user_id FROM sessions WHERE token_hash = ?", (token_hash,)
        ) as cur:
            row = await cur.fetchone()
        await conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
        if row is not None and actor is not None:
            entity_id = getattr(actor, "public_id", str(row["user_id"]))
            await audit_record(
                conn,
                actor=actor,
                action="user.logout",
                entity_type="user",
                entity_id=entity_id,
                after={"session_deleted": True},
                ip=ip,
            )


async def delete_user_sessions(db: Database, user_id: int) -> int:
    """Delete every session belonging to ``user_id``; returns the row count."""
    async with db.transaction() as conn:
        cur = await conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        return cur.rowcount or 0
