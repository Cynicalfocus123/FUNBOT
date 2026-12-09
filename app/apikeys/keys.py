"""API key storage.

The raw key is shown to its owner exactly once (``POST /me/api-keys``); only its
SHA-256 hash is stored, so a database leak does not hand out working
credentials. The first eight characters are kept in clear text as ``prefix``
purely so the UI can identify a key without revealing it.
"""

from __future__ import annotations

import hashlib
import secrets
from typing import Any, Mapping

from ..db import Database
from ..util import iso

#: Every generated key starts with this marker so leaked strings are greppable.
KEY_PREFIX = "smm_"
#: How many leading characters identify a key in the UI.
PREFIX_LENGTH = 8
#: A customer may hold at most this many unrevoked keys.
MAX_ACTIVE_KEYS = 5


def generate_key() -> str:
    """A fresh ``smm_`` + ``token_urlsafe(32)`` key (returned once, never stored)."""
    return KEY_PREFIX + secrets.token_urlsafe(32)


def hash_key(raw: str) -> str:
    """SHA-256 hex digest stored in ``api_keys.key_hash``."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def key_prefix(raw: str) -> str:
    return raw[:PREFIX_LENGTH]


async def count_active(db: Database, user_id: int) -> int:
    row = await db.fetchone(
        "SELECT COUNT(*) AS n FROM api_keys WHERE user_id = ? AND revoked_at IS NULL",
        (user_id,),
    )
    return int(row["n"]) if row is not None else 0


async def find_active(db: Database, raw_key: str) -> Any | None:
    """The live key row for a presented key, or ``None`` (unknown or revoked)."""
    if not raw_key:
        return None
    return await db.fetchone(
        "SELECT * FROM api_keys WHERE key_hash = ? AND revoked_at IS NULL",
        (hash_key(raw_key),),
    )


async def touch(db: Database, key_id: int) -> None:
    """Record that a key was just used."""
    async with db.transaction() as conn:
        await conn.execute(
            "UPDATE api_keys SET last_used_at = ? WHERE id = ?", (iso(), key_id)
        )


def key_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    """A stored key as returned by the API: never includes the secret."""
    return {
        "id": row["id"],
        "prefix": row["prefix"],
        "name": row["name"],
        "created_at": row["created_at"],
        "last_used_at": row["last_used_at"],
        "revoked_at": row["revoked_at"],
        "active": row["revoked_at"] is None,
    }
