"""Create the first administrator, or promote an existing account.

Run from the project root::

    python -m scripts.create_admin --username NAME --email EMAIL

The password is read with :func:`getpass` twice (it must match) and is never
printed, logged or echoed.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
from typing import Sequence

from app.audit import record as audit_record
from app.auth.accounts import create_user
from app.auth.passwords import hash_password
from app.config import Settings
from app.db import Database
from app.models import Role
from app.util import iso

_MIN_PASSWORD_LENGTH = 8


def _read_password() -> str:
    password = getpass.getpass("Password: ")
    confirm = getpass.getpass("Repeat password: ")
    if password != confirm:
        raise SystemExit("error: passwords do not match")
    if len(password) < _MIN_PASSWORD_LENGTH:
        raise SystemExit(
            f"error: password must be at least {_MIN_PASSWORD_LENGTH} characters"
        )
    return password


async def ensure_admin(
    db: Database, *, username: str, email: str, password: str
) -> tuple[str, str]:
    """Create an admin (or promote the account with ``email``).

    Returns ``(public_id, action)`` where ``action`` is ``"created"`` or
    ``"promoted"``. The password itself never leaves this function.
    """
    password_hash = hash_password(password)
    now = iso()

    async with db.transaction() as conn:
        async with conn.execute(
            "SELECT id, public_id, role FROM users WHERE email = ?", (email,)
        ) as cur:
            existing = await cur.fetchone()

        if existing is not None:
            await conn.execute(
                "UPDATE users SET role = ?, updated_at = ? WHERE id = ?",
                (Role.ADMIN.value, now, existing["id"]),
            )
            await audit_record(
                conn,
                actor=None,
                action="user.role",
                entity_type="user",
                entity_id=existing["public_id"],
                before={"role": existing["role"]},
                after={"role": Role.ADMIN.value},
            )
            return existing["public_id"], "promoted"

        async with conn.execute(
            "SELECT 1 FROM users WHERE username = ?", (username,)
        ) as cur:
            if await cur.fetchone() is not None:
                raise SystemExit(
                    f"error: username {username!r} is already used by a different account"
                )

        user_id = await create_user(
            conn,
            username=username,
            email=email,
            password_hash=password_hash,
            role=Role.ADMIN,
        )
        async with conn.execute(
            "SELECT public_id FROM users WHERE id = ?", (user_id,)
        ) as cur:
            row = await cur.fetchone()
        return row["public_id"], "created"


async def _run(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.create_admin",
        description="Create the first admin account or promote an existing user.",
    )
    parser.add_argument("--username", required=True, help="username for a new account")
    parser.add_argument("--email", required=True, help="account email (looked up case-insensitively)")
    args = parser.parse_args(argv)

    settings = Settings()
    db = Database(settings.database_path)
    await db.migrate()
    try:
        password = _read_password()
        public_id, action = await ensure_admin(
            db, username=args.username, email=args.email, password=password
        )
    finally:
        await db.close()

    print(f"admin {action}: {args.username} <{args.email}> (public_id={public_id})")
    return 0


def main() -> None:
    raise SystemExit(asyncio.run(_run()))


if __name__ == "__main__":
    main()
