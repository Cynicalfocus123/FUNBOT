"""API key management for logged-in customers.

A key is shown once, then only its prefix and metadata remain visible. Creation
and revocation both write an ``audit_log`` row in the same transaction as the
change; the raw key is never written to the audit trail.

The two operations live in :func:`issue_key` / :func:`revoke_key` so the API
dashboard (``app/apikeys/dashboard.py``) reuses exactly the same rules — the
five-active-key ceiling, the audit trail and the one-time secret — instead of
reimplementing them.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from ..audit import record as audit_record
from ..auth.deps import get_current_user
from ..db import Database
from ..models import ApiKeyCreateRequest, User
from ..util import iso
from .keys import (
    MAX_ACTIVE_KEYS,
    generate_key,
    hash_key,
    key_payload,
    key_prefix,
)

router = APIRouter(prefix="/me", tags=["me"])


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


async def issue_key(
    db: Database,
    user: User,
    name: str,
    *,
    ip: str | None = None,
) -> dict[str, object]:
    """Create a key, returning it (with the secret) exactly once.

    Enforces ``MAX_ACTIVE_KEYS`` (429) and writes the ``api_key.create`` audit
    row in the same transaction as the insert.
    """
    raw_key = generate_key()
    prefix = key_prefix(raw_key)
    async with db.transaction() as conn:
        async with conn.execute(
            "SELECT COUNT(*) AS n FROM api_keys WHERE user_id = ? AND revoked_at IS NULL",
            (user.id,),
        ) as cur:
            active = await cur.fetchone()
        if int(active["n"]) >= MAX_ACTIVE_KEYS:
            raise HTTPException(
                status_code=429,
                detail=(
                    f"you already have {MAX_ACTIVE_KEYS} active API keys; "
                    "revoke one before creating another"
                ),
            )
        cursor = await conn.execute(
            "INSERT INTO api_keys (user_id, prefix, key_hash, name, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (user.id, prefix, hash_key(raw_key), name, iso()),
        )
        key_id = int(cursor.lastrowid or 0)
        await audit_record(
            conn,
            actor=user,
            action="api_key.create",
            entity_type="api_key",
            entity_id=key_id,
            after={"prefix": prefix, "name": name},
            ip=ip,
        )
    row = await db.fetchone("SELECT * FROM api_keys WHERE id = ?", (key_id,))
    body = key_payload(row)
    # The one and only time the secret is returned. Never logged, never stored.
    body["key"] = raw_key
    return body


async def revoke_key(
    db: Database,
    user: User,
    key_id: int,
    *,
    ip: str | None = None,
) -> dict[str, object]:
    """Revoke one of ``user``'s own keys (404 for someone else's key).

    Revoking twice is a 409. The ``api_key.revoke`` audit row is written in the
    same transaction as the update.
    """
    row = await db.fetchone(
        "SELECT * FROM api_keys WHERE id = ? AND user_id = ?", (key_id, user.id)
    )
    if row is None:
        raise HTTPException(status_code=404, detail="API key not found")
    if row["revoked_at"] is not None:
        raise HTTPException(status_code=409, detail="API key is already revoked")
    now = iso()
    async with db.transaction() as conn:
        cursor = await conn.execute(
            "UPDATE api_keys SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
            (now, key_id),
        )
        if (cursor.rowcount or 0) == 0:
            raise HTTPException(status_code=409, detail="API key is already revoked")
        await audit_record(
            conn,
            actor=user,
            action="api_key.revoke",
            entity_type="api_key",
            entity_id=key_id,
            before={"revoked_at": None},
            after={"revoked_at": now, "prefix": row["prefix"]},
            ip=ip,
        )
    refreshed = await db.fetchone("SELECT * FROM api_keys WHERE id = ?", (key_id,))
    return key_payload(refreshed)


@router.post("/api-keys", status_code=201)
async def create_api_key(
    payload: ApiKeyCreateRequest,
    request: Request,
    user: User = Depends(get_current_user),
) -> dict[str, object]:
    """Create a key and return it **once**; only its hash is stored."""
    return await issue_key(
        request.app.state.db, user, payload.name, ip=_client_ip(request)
    )


@router.get("/api-keys")
async def list_api_keys(
    request: Request, user: User = Depends(get_current_user)
) -> list[dict[str, object]]:
    """The caller's keys, newest first, without any secret material."""
    rows = await request.app.state.db.fetchall(
        "SELECT * FROM api_keys WHERE user_id = ? ORDER BY id DESC", (user.id,)
    )
    return [key_payload(row) for row in rows]


@router.post("/api-keys/{key_id}/revoke")
async def revoke_api_key(
    key_id: int, request: Request, user: User = Depends(get_current_user)
) -> dict[str, object]:
    """Revoke one of the caller's keys. Revoking twice is a conflict."""
    return await revoke_key(
        request.app.state.db, user, key_id, ip=_client_ip(request)
    )
