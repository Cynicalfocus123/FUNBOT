"""Append-only audit trail: who changed what, and when.

``record`` runs inside the caller's transaction, so the audit row and the change
it describes commit together or not at all. :func:`redact` strips secrets before
anything is serialised to ``before_json`` / ``after_json``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

import aiosqlite

from .models import User
from .util import dumps, iso

#: Key names removed at any depth of an audit snapshot.
_REDACTED_KEYS = frozenset(
    {"password", "password_hash", "token", "api_key", "secret", "key"}
)


@dataclass(frozen=True, slots=True)
class Actor:
    """An audit actor that is not a full :class:`User` (e.g. ``admin-key``)."""

    user_id: int | None
    label: str


def redact(value: Any) -> Any:
    """Recursively drop sensitive keys from mappings and sequences."""
    if isinstance(value, Mapping):
        return {
            key: redact(item)
            for key, item in value.items()
            if str(key).lower() not in _REDACTED_KEYS
        }
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    return value


def _resolve_actor(actor: "Actor | User | str | None") -> Actor:
    if actor is None:
        return Actor(None, "system")
    if isinstance(actor, Actor):
        return actor
    if isinstance(actor, User):
        return Actor(actor.id, actor.username)
    if isinstance(actor, str):
        return Actor(None, actor or "system")
    raise TypeError(f"unsupported audit actor: {type(actor)!r}")


def _snapshot(value: Any) -> str | None:
    if value is None:
        return None
    return dumps(redact(value))


async def record(
    conn: aiosqlite.Connection,
    *,
    actor: "Actor | User | str | None",
    action: str,
    entity_type: str,
    entity_id: Any,
    before: Any = None,
    after: Any = None,
    ip: str | None = None,
) -> int:
    """Insert one audit row inside the caller's transaction; returns its id."""
    person = _resolve_actor(actor)
    cursor = await conn.execute(
        "INSERT INTO audit_log (at, actor_user_id, actor_label, action, entity_type,"
        " entity_id, before_json, after_json, ip)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            iso(),
            person.user_id,
            person.label,
            action,
            entity_type,
            str(entity_id),
            _snapshot(before),
            _snapshot(after),
            ip,
        ),
    )
    return cursor.lastrowid or 0
