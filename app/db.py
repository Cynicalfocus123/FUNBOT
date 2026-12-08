"""SQLite persistence layer.

Design notes
------------
* One connection per process, guarded by an ``asyncio.Lock`` for write
  transactions. SQLite in WAL mode allows concurrent readers in other
  processes (the API and the worker can run separately) while serialising
  writers; that is exactly the shape this workload needs.
* Write paths always use ``BEGIN IMMEDIATE`` so two workers cannot interleave
  a read-then-write claim.
* The schema is versioned; :meth:`Database.migrate` is idempotent and safe to
  call on every boot.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import timedelta
from pathlib import Path
from typing import Any, AsyncIterator, Sequence

import aiosqlite

from .util import iso, utc_now

SCHEMA_VERSION = 1

_DDL = """
CREATE TABLE IF NOT EXISTS schema_version (
    version    INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS providers (
    code       TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    adapter    TEXT NOT NULL,
    base_url   TEXT,
    enabled    INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS services (
    code                  TEXT PRIMARY KEY,
    platform              TEXT NOT NULL,
    target_kind           TEXT NOT NULL,
    action                TEXT NOT NULL,
    name                  TEXT NOT NULL,
    description           TEXT NOT NULL DEFAULT '',
    min_quantity          INTEGER NOT NULL,
    max_quantity          INTEGER NOT NULL,
    price_per_1000_cents  INTEGER NOT NULL,
    provider_code         TEXT NOT NULL REFERENCES providers(code),
    enabled               INTEGER NOT NULL DEFAULT 1,
    created_at            TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    public_id       TEXT NOT NULL UNIQUE,
    platform        TEXT NOT NULL,
    service_code    TEXT NOT NULL REFERENCES services(code),
    target_input    TEXT NOT NULL,
    target_url      TEXT NOT NULL,
    target_id       TEXT NOT NULL,
    target_kind     TEXT NOT NULL,
    quantity        INTEGER NOT NULL CHECK (quantity > 0),
    status          TEXT NOT NULL,
    priority        INTEGER NOT NULL DEFAULT 0,
    attempts        INTEGER NOT NULL DEFAULT 0,
    max_attempts    INTEGER NOT NULL,
    next_attempt_at TEXT NOT NULL,
    locked_by       TEXT,
    locked_at       TEXT,
    lease_expires_at TEXT,
    provider_ref    TEXT,
    last_error      TEXT,
    external_ref    TEXT,
    idempotency_key TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    completed_at    TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_orders_public_id ON orders(public_id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_orders_idempotency
    ON orders(idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_orders_claim
    ON orders(status, next_attempt_at, priority DESC, id);
CREATE INDEX IF NOT EXISTS ix_orders_platform_service
    ON orders(platform, service_code, created_at);
CREATE INDEX IF NOT EXISTS ix_orders_customer_ref
    ON orders(external_ref);

CREATE TABLE IF NOT EXISTS order_events (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    at       TEXT NOT NULL,
    kind     TEXT NOT NULL,
    message  TEXT,
    payload  TEXT
);
CREATE INDEX IF NOT EXISTS ix_order_events_order ON order_events(order_id, id);

CREATE TABLE IF NOT EXISTS execution_log (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    at       TEXT NOT NULL,
    level    TEXT NOT NULL,
    source   TEXT NOT NULL,
    order_id INTEGER,
    message  TEXT NOT NULL,
    payload  TEXT
);
CREATE INDEX IF NOT EXISTS ix_execution_log_at ON execution_log(at DESC);
"""

# Provider rows. ``manual`` is the default: orders wait for an operator. Any
# other adapter must present legitimate fulfilment credentials.
_SEED_PROVIDERS: tuple[tuple[str, str, str, str | None, int], ...] = (
    ("manual", "Manual / operator fulfilment", "manual", None, 1),
)

# A minimal catalog. Operator-specific services are added by upserting rows
# through :meth:`Database.upsert_service`.
_SEED_SERVICES = (
    # code, platform, target_kind, action, name, description, min, max, cents/1k, provider
    ("ig_followers", "instagram", "profile", "follow", "Instagram Followers",
     "Followers delivered to an Instagram profile.", 100, 100_000, 120, "manual"),
    ("ig_likes", "instagram", "post", "like", "Instagram Likes",
     "Likes delivered to a post or reel.", 50, 50_000, 35, "manual"),
    ("tt_views", "tiktok", "video", "view", "TikTok Video Views",
     "Views delivered to a TikTok video.", 1_000, 5_000_000, 15, "manual"),
    ("yt_likes", "youtube", "video", "like", "YouTube Likes",
     "Likes delivered to a YouTube video.", 50, 50_000, 90, "manual"),
    ("yt_subs", "youtube", "channel", "subscribe", "YouTube Subscribers",
     "Subscribers delivered to a YouTube channel.", 100, 200_000, 220, "manual"),
    ("x_followers", "twitter", "profile", "follow", "X / Twitter Followers",
     "Followers delivered to an X profile.", 100, 100_000, 180, "manual"),
    ("fb_likes", "facebook", "post", "like", "Facebook Post Likes",
     "Reactions delivered to a Facebook post.", 50, 50_000, 80, "manual"),
)


class Database:
    """Async wrapper around a single SQLite connection."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        self._conn: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

    # -- lifecycle ---------------------------------------------------------
    async def connect(self) -> None:
        if self._conn is not None:
            return
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None -> autocommit; transactions are explicit below.
        self._conn = await aiosqlite.connect(self.path, isolation_level=None)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA foreign_keys = ON")
        await self._conn.execute("PRAGMA busy_timeout = 5000")
        if self.path != ":memory:":
            await self._conn.execute("PRAGMA journal_mode = WAL")
            await self._conn.execute("PRAGMA synchronous = NORMAL")

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database.connect() has not been awaited")
        return self._conn

    # -- primitives --------------------------------------------------------
    @contextlib.asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """Serialised write transaction (``BEGIN IMMEDIATE``).

        Using IMMEDIATE takes the write lock up front, which turns a
        read-then-write race (two workers claiming one order) into a wait.
        """
        async with self._write_lock:
            await self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
            except BaseException:
                with contextlib.suppress(Exception):
                    await self.conn.execute("ROLLBACK")
                raise
            else:
                await self.conn.execute("COMMIT")

    async def fetchone(self, sql: str, params: Sequence[Any] = ()) -> aiosqlite.Row | None:
        async with self.conn.execute(sql, params) as cur:
            return await cur.fetchone()

    async def fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[aiosqlite.Row]:
        async with self.conn.execute(sql, params) as cur:
            return list(await cur.fetchall())

    async def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        """Single autocommitted statement; returns ``lastrowid``."""
        async with self.conn.execute(sql, params) as cur:
            return cur.lastrowid or 0

    # -- schema ------------------------------------------------------------
    async def migrate(self) -> None:
        """Create or upgrade the schema. Idempotent."""
        await self.connect()
        await self.conn.executescript(_DDL)
        row = await self.fetchone("SELECT MAX(version) AS v FROM schema_version")
        current = row["v"] if row and row["v"] is not None else 0
        if current < SCHEMA_VERSION:
            await self.execute(
                "INSERT OR IGNORE INTO schema_version (version, applied_at) VALUES (?, ?)",
                (SCHEMA_VERSION, iso()),
            )
        await self._seed()

    async def _seed(self) -> None:
        now = iso()
        async with self.transaction() as conn:
            for code, name, adapter, base_url, enabled in _SEED_PROVIDERS:
                await conn.execute(
                    "INSERT OR IGNORE INTO providers (code, name, adapter, base_url, enabled, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (code, name, adapter, base_url, enabled, now),
                )
            for (
                code, platform, target_kind, action, name, description,
                min_q, max_q, cents, provider,
            ) in _SEED_SERVICES:
                await conn.execute(
                    "INSERT OR IGNORE INTO services (code, platform, target_kind, action, name,"
                    " description, min_quantity, max_quantity, price_per_1000_cents,"
                    " provider_code, enabled, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)",
                    (code, platform, target_kind, action, name, description,
                     min_q, max_q, cents, provider, now),
                )

    # -- catalog helpers ---------------------------------------------------
    async def get_service(self, code: str) -> aiosqlite.Row | None:
        return await self.fetchone("SELECT * FROM services WHERE code = ?", (code,))

    async def list_services(self, enabled_only: bool = True) -> list[aiosqlite.Row]:
        sql = "SELECT * FROM services"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY platform, target_kind, code"
        return await self.fetchall(sql)

    async def upsert_service(
        self,
        *,
        code: str,
        platform: str,
        target_kind: str,
        action: str,
        name: str,
        description: str = "",
        min_quantity: int = 1,
        max_quantity: int = 1_000_000,
        price_per_1000_cents: int = 0,
        provider_code: str = "manual",
        enabled: bool = True,
    ) -> None:
        """Operator-facing catalog maintenance (used by admin tooling/tests)."""
        async with self.transaction() as conn:
            await conn.execute(
                "INSERT INTO services (code, platform, target_kind, action, name, description,"
                " min_quantity, max_quantity, price_per_1000_cents, provider_code, enabled, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(code) DO UPDATE SET platform=excluded.platform,"
                " target_kind=excluded.target_kind, action=excluded.action, name=excluded.name,"
                " description=excluded.description, min_quantity=excluded.min_quantity,"
                " max_quantity=excluded.max_quantity,"
                " price_per_1000_cents=excluded.price_per_1000_cents,"
                " provider_code=excluded.provider_code, enabled=excluded.enabled",
                (code, platform, target_kind, action, name, description, min_quantity,
                 max_quantity, price_per_1000_cents, provider_code, int(enabled), iso()),
            )

    # -- housekeeping ------------------------------------------------------
    async def prune_logs(self, older_than_days: int = 30) -> int:
        """Delete execution log rows older than N days; returns rows removed."""
        cutoff = iso(utc_now() - timedelta(days=older_than_days))
        async with self.transaction() as conn:
            cur = await conn.execute(
                "DELETE FROM execution_log WHERE at < ?", (cutoff,)
            )
            return cur.rowcount or 0
