"""Test helpers shared by the API test modules (never shipped to ``live/``)."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

from app.db import Database
from app.models import WalletKind
from app.wallet import apply as wallet_apply

PASSWORD = "test-password-123"


def _connect(db_path: str | Path) -> sqlite3.Connection:
    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    return connection


def execute(db_path: str | Path, statement: str, params: tuple = ()) -> None:
    connection = _connect(db_path)
    try:
        connection.execute(statement, params)
        connection.commit()
    finally:
        connection.close()


def fetchone(db_path: str | Path, statement: str, params: tuple = ()):
    connection = _connect(db_path)
    try:
        return connection.execute(statement, params).fetchone()
    finally:
        connection.close()


def user_id(db_path: str | Path, username: str) -> int:
    row = fetchone(db_path, "SELECT id FROM users WHERE username = ?", (username,))
    if row is None:
        raise AssertionError(f"no user {username!r}")
    return int(row["id"])


def promote(db_path: str | Path, username: str) -> None:
    execute(db_path, "UPDATE users SET role = 'admin' WHERE username = ?", (username,))


def fund(db_path: str | Path, username: str, amount_cents: int) -> None:
    """Top up a test user through the real wallet (so the journal stays consistent)."""
    asyncio.run(_fund(db_path, username, amount_cents))


async def _fund(db_path: str | Path, username: str, amount_cents: int) -> None:
    db = Database(str(db_path))
    await db.connect()
    try:
        row = await db.fetchone("SELECT id FROM users WHERE username = ?", (username,))
        if row is None:
            raise AssertionError(f"no user {username!r}")
        async with db.transaction() as conn:
            await wallet_apply(
                conn,
                int(row["id"]),
                amount_cents,
                WalletKind.DEPOSIT,
                note="test funding",
            )
    finally:
        await db.close()


def signup(
    client,
    *,
    username: str,
    email: str | None = None,
    password: str = PASSWORD,
) -> dict:
    response = client.post(
        "/auth/signup",
        json={
            "username": username,
            "email": email or f"{username}@example.com",
            "password": password,
            "accept_terms": True,
        },
    )
    if response.status_code != 201:
        raise AssertionError(f"signup failed: {response.status_code} {response.text}")
    return response.json()


def signup_admin(
    client,
    db_path: str | Path,
    *,
    username: str = "admin",
    email: str | None = None,
    fund_cents: int = 10_000_000,
) -> dict:
    body = signup(client, username=username, email=email)
    promote(db_path, username)
    fund(db_path, username, fund_cents)
    return body
