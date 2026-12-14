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

# Version 2 introduces the account/billing vocabulary: users own orders, a
# session is a hashed bearer token, and every balance change is journaled.
# ``orders`` is extended with ADD COLUMN only so existing rows are untouched.
_DDL_V2 = """
CREATE TABLE IF NOT EXISTS users (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    public_id      TEXT NOT NULL UNIQUE,
    username       TEXT NOT NULL UNIQUE COLLATE NOCASE,
    email          TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash  TEXT NOT NULL,
    role           TEXT NOT NULL DEFAULT 'customer'
                   CHECK (role IN ('customer', 'reseller', 'admin')),
    status         TEXT NOT NULL DEFAULT 'active'
                   CHECK (status IN ('active', 'banned')),
    balance_cents  INTEGER NOT NULL DEFAULT 0 CHECK (balance_cents >= 0),
    referral_code  TEXT UNIQUE,
    referred_by    INTEGER REFERENCES users(id),
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    last_login_at  TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    ip         TEXT,
    user_agent TEXT
);
CREATE INDEX IF NOT EXISTS ix_sessions_user ON sessions(user_id);

CREATE TABLE IF NOT EXISTS wallet_transactions (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id             INTEGER NOT NULL REFERENCES users(id),
    kind                TEXT NOT NULL CHECK (kind IN ('deposit', 'order_charge', 'refund',
                           'admin_credit', 'admin_debit', 'referral_commission')),
    amount_cents        INTEGER NOT NULL,
    balance_after_cents INTEGER NOT NULL,
    order_id            INTEGER NULL REFERENCES orders(id),
    note                TEXT,
    created_by          INTEGER NULL REFERENCES users(id),
    created_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_wallet_transactions_user
    ON wallet_transactions(user_id, id);

CREATE TABLE IF NOT EXISTS deposit_requests (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL REFERENCES users(id),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    method       TEXT NOT NULL,
    reference    TEXT,
    status       TEXT NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'approved', 'rejected')),
    created_at   TEXT NOT NULL,
    decided_at   TEXT,
    decided_by   INTEGER NULL REFERENCES users(id),
    note         TEXT
);

ALTER TABLE orders ADD COLUMN user_id INTEGER NULL REFERENCES users(id);
ALTER TABLE orders ADD COLUMN charge_cents INTEGER NOT NULL DEFAULT 0;
ALTER TABLE orders ADD COLUMN refunded_cents INTEGER NOT NULL DEFAULT 0;
ALTER TABLE orders ADD COLUMN delivered_quantity INTEGER NULL;
CREATE INDEX IF NOT EXISTS ix_orders_user ON orders(user_id, created_at);
"""

# Version 3 adds the append-only audit trail. ``before_json``/``after_json``
# hold redacted snapshots so who-changed-what can be reconstructed later.
_DDL_V3 = """
CREATE TABLE IF NOT EXISTS audit_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    at            TEXT NOT NULL,
    actor_user_id INTEGER NULL REFERENCES users(id),
    actor_label   TEXT NOT NULL,
    action        TEXT NOT NULL,
    entity_type   TEXT NOT NULL,
    entity_id     TEXT NOT NULL,
    before_json   TEXT,
    after_json    TEXT,
    ip            TEXT
);
CREATE INDEX IF NOT EXISTS ix_audit_log_entity ON audit_log(entity_type, entity_id);
CREATE INDEX IF NOT EXISTS ix_audit_log_at ON audit_log(at DESC);
"""

# Version 4 adds the customer-facing catalog (categories, tiers, refill/drip
# metadata), the role/bulk pricing rules, order cost + drip fields, and refill
# requests. ``services`` gains columns only; uniqueness for the customer-facing
# number is enforced with an index because SQLite cannot ADD a UNIQUE column.
_DDL_V4 = """
CREATE TABLE IF NOT EXISTS categories (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    platform   TEXT NOT NULL,
    name       TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0,
    enabled    INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    UNIQUE (platform, name)
);

CREATE TABLE IF NOT EXISTS price_rules (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    service_code TEXT NULL,
    role         TEXT NULL,
    min_quantity INTEGER NOT NULL DEFAULT 0,
    discount_bps INTEGER NOT NULL CHECK (discount_bps BETWEEN 0 AND 9000),
    enabled      INTEGER NOT NULL DEFAULT 1,
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS refill_requests (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id   INTEGER NOT NULL REFERENCES orders(id),
    user_id    INTEGER NOT NULL REFERENCES users(id),
    status     TEXT NOT NULL DEFAULT 'pending'
               CHECK (status IN ('pending', 'done', 'rejected')),
    created_at TEXT NOT NULL,
    decided_at TEXT,
    note       TEXT
);

ALTER TABLE services ADD COLUMN public_id INTEGER;
ALTER TABLE services ADD COLUMN category_id INTEGER REFERENCES categories(id);
ALTER TABLE services ADD COLUMN tier TEXT;
ALTER TABLE services ADD COLUMN cost_per_1000_cents INTEGER NOT NULL DEFAULT 0;
ALTER TABLE services ADD COLUMN refill_days INTEGER NOT NULL DEFAULT 0;
ALTER TABLE services ADD COLUMN start_time_text TEXT;
ALTER TABLE services ADD COLUMN avg_time_minutes INTEGER;
ALTER TABLE services ADD COLUMN drip_feed_allowed INTEGER NOT NULL DEFAULT 0;
ALTER TABLE services ADD COLUMN cancel_allowed INTEGER NOT NULL DEFAULT 1;
ALTER TABLE services ADD COLUMN tags TEXT;
ALTER TABLE services ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0;

UPDATE services SET public_id = 1000 + rowid WHERE public_id IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_services_public_id ON services(public_id);

ALTER TABLE orders ADD COLUMN cost_cents INTEGER NOT NULL DEFAULT 0;
ALTER TABLE orders ADD COLUMN drip_runs INTEGER;
ALTER TABLE orders ADD COLUMN drip_interval_minutes INTEGER;

CREATE UNIQUE INDEX IF NOT EXISTS ux_refill_requests_pending
    ON refill_requests(order_id) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS ix_refill_requests_user
    ON refill_requests(user_id, id);
"""

# Version 5 connects provider accounts: the API key is referenced by env-var
# NAME only (never stored here), and services map to one upstream service id
# with an optional fallback provider.
_DDL_V5 = """
ALTER TABLE providers ADD COLUMN api_key_env TEXT;
ALTER TABLE providers ADD COLUMN markup_bps INTEGER NOT NULL DEFAULT 3000;
ALTER TABLE providers ADD COLUMN balance_cents INTEGER;
ALTER TABLE providers ADD COLUMN balance_checked_at TEXT;
ALTER TABLE providers ADD COLUMN last_sync_at TEXT;
ALTER TABLE providers ADD COLUMN last_error TEXT;

ALTER TABLE services ADD COLUMN provider_service_id TEXT;
ALTER TABLE services ADD COLUMN fallback_provider_code TEXT;
ALTER TABLE services ADD COLUMN fallback_provider_service_id TEXT;

CREATE INDEX IF NOT EXISTS ix_services_provider
    ON services(provider_code, provider_service_id);
"""

# Version 6 adds the support desk: tickets, their threaded replies (public and
# staff-internal), the attachments stored for a reply, and reusable canned
# responses. New tables only: no existing table is touched.
_DDL_V6 = """
CREATE TABLE IF NOT EXISTS tickets (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    public_id         TEXT NOT NULL UNIQUE,
    user_id           INTEGER NOT NULL REFERENCES users(id),
    subject           TEXT NOT NULL,
    category          TEXT NOT NULL
                      CHECK (category IN ('order', 'payment', 'refill', 'api',
                                          'account', 'other')),
    priority          TEXT NOT NULL DEFAULT 'normal'
                      CHECK (priority IN ('low', 'normal', 'high', 'urgent')),
    status            TEXT NOT NULL DEFAULT 'open'
                      CHECK (status IN ('open', 'pending_customer',
                                        'pending_staff', 'resolved', 'closed')),
    order_id          INTEGER NULL REFERENCES orders(id),
    assigned_to       INTEGER NULL REFERENCES users(id),
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    first_response_at TEXT,
    resolved_at       TEXT
);

CREATE INDEX IF NOT EXISTS ix_tickets_user ON tickets(user_id, id);
CREATE INDEX IF NOT EXISTS ix_tickets_status ON tickets(status, priority, id);
CREATE INDEX IF NOT EXISTS ix_tickets_assigned ON tickets(assigned_to, id);
CREATE INDEX IF NOT EXISTS ix_tickets_order ON tickets(order_id);

CREATE TABLE IF NOT EXISTS ticket_replies (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id     INTEGER NOT NULL REFERENCES tickets(id),
    author_id     INTEGER NOT NULL REFERENCES users(id),
    is_staff      INTEGER NOT NULL,
    body          TEXT NOT NULL,
    internal_note INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_ticket_replies_ticket ON ticket_replies(ticket_id, id);

CREATE TABLE IF NOT EXISTS ticket_attachments (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    reply_id      INTEGER REFERENCES ticket_replies(id),
    stored_name   TEXT NOT NULL,
    original_name TEXT NOT NULL,
    mime          TEXT NOT NULL,
    size_bytes    INTEGER NOT NULL,
    created_at    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_ticket_attachments_reply
    ON ticket_attachments(reply_id);

CREATE TABLE IF NOT EXISTS canned_responses (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    title      TEXT NOT NULL,
    body       TEXT NOT NULL,
    enabled    INTEGER NOT NULL DEFAULT 1,
    created_by INTEGER NULL REFERENCES users(id),
    created_at TEXT NOT NULL
);
"""

# Version 7 indexes the analytics/reporting paths. Reports filter and group by
# ``created_at`` and count by ``status``; every index here is additive and does
# not change any existing row or constraint.
_DDL_V7 = """
CREATE INDEX IF NOT EXISTS ix_orders_created_at ON orders(created_at);
CREATE INDEX IF NOT EXISTS ix_orders_status_created ON orders(status, created_at);
CREATE INDEX IF NOT EXISTS ix_orders_status_updated ON orders(status, updated_at);
CREATE INDEX IF NOT EXISTS ix_users_created_at ON users(created_at);
CREATE INDEX IF NOT EXISTS ix_deposit_requests_status_decided
    ON deposit_requests(status, decided_at);
CREATE INDEX IF NOT EXISTS ix_wallet_transactions_created
    ON wallet_transactions(created_at);
CREATE INDEX IF NOT EXISTS ix_refill_requests_status ON refill_requests(status, id);
"""

# Version 8 stores customer API keys. Only a SHA-256 hash is kept; ``prefix`` is
# the first eight characters shown in the UI so a key can be identified without
# ever displaying it again.
_DDL_V8 = """
CREATE TABLE IF NOT EXISTS api_keys (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL REFERENCES users(id),
    prefix       TEXT NOT NULL,
    key_hash     TEXT NOT NULL UNIQUE,
    name         TEXT,
    created_at   TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at   TEXT
);

CREATE INDEX IF NOT EXISTS ix_api_keys_user ON api_keys(user_id, id);
"""

# Version 9 adds the notification outbox, customer webhooks and per-user email
# preferences. Delivery is decoupled from the change that produced it: rows are
# written inside the affecting transaction and a sender loop works through them.
_DDL_V9 = """
CREATE TABLE IF NOT EXISTS notification_outbox (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    channel         TEXT NOT NULL CHECK (channel IN ('email', 'webhook')),
    user_id         INTEGER NULL REFERENCES users(id),
    event           TEXT NOT NULL,
    target          TEXT NOT NULL,
    payload_json    TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'sent', 'failed')),
    attempts        INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT,
    last_error      TEXT,
    created_at      TEXT NOT NULL,
    sent_at         TEXT
);
CREATE INDEX IF NOT EXISTS ix_notification_outbox_due
    ON notification_outbox(status, next_attempt_at);
CREATE INDEX IF NOT EXISTS ix_notification_outbox_user
    ON notification_outbox(user_id, created_at);
CREATE INDEX IF NOT EXISTS ix_notification_outbox_event
    ON notification_outbox(event, created_at);

CREATE TABLE IF NOT EXISTS user_webhooks (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(id),
    url        TEXT NOT NULL,
    secret     TEXT NOT NULL,
    events     TEXT,
    enabled    INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_user_webhooks_user ON user_webhooks(user_id, id);

CREATE TABLE IF NOT EXISTS user_notification_prefs (
    user_id              INTEGER PRIMARY KEY REFERENCES users(id),
    email_order_updates  INTEGER NOT NULL DEFAULT 1,
    email_ticket_replies INTEGER NOT NULL DEFAULT 1,
    email_low_balance    INTEGER NOT NULL DEFAULT 1
);
"""

# Version 10 adds referral commissions. ``referral_commissions`` holds one row
# per order (UNIQUE order_id); ``referral_adjustments`` carries a negative
# correction forward when an already-paid commission is reversed.
_DDL_V10 = """
CREATE TABLE IF NOT EXISTS referral_commissions (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    referrer_id      INTEGER NOT NULL REFERENCES users(id),
    referred_user_id INTEGER NOT NULL REFERENCES users(id),
    order_id         INTEGER NOT NULL UNIQUE REFERENCES orders(id),
    amount_cents     INTEGER NOT NULL,
    status           TEXT NOT NULL
                     CHECK (status IN ('held', 'available', 'paid', 'reversed')),
    available_at     TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    paid_at          TEXT
);
CREATE INDEX IF NOT EXISTS ix_referral_commissions_referrer
    ON referral_commissions(referrer_id, status, id);
CREATE INDEX IF NOT EXISTS ix_referral_commissions_referred
    ON referral_commissions(referred_user_id, id);

CREATE TABLE IF NOT EXISTS referral_adjustments (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    referrer_id   INTEGER NOT NULL REFERENCES users(id),
    commission_id INTEGER UNIQUE REFERENCES referral_commissions(id),
    amount_cents  INTEGER NOT NULL CHECK (amount_cents <> 0),
    reason        TEXT NOT NULL,
    settled_at    TEXT,
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_referral_adjustments_referrer
    ON referral_adjustments(referrer_id, settled_at);
"""

# Version 11 adds the cross-process job runner ledger (``job_runs``) and the
# local drip-feed schedule. A job only starts when it can take its ``job_runs``
# row lock, so two API/worker processes never run the same job concurrently.
_DDL_V11 = """
CREATE TABLE IF NOT EXISTS job_runs (
    name             TEXT PRIMARY KEY,
    locked_by        TEXT,
    locked_until     TEXT,
    last_started_at  TEXT,
    last_finished_at TEXT,
    last_status      TEXT,
    last_error       TEXT
);
CREATE INDEX IF NOT EXISTS ix_job_runs_locked_until ON job_runs(locked_until);

CREATE TABLE IF NOT EXISTS drip_runs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id     INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    run_number   INTEGER NOT NULL,
    quantity     INTEGER NOT NULL,
    scheduled_at TEXT NOT NULL,
    started_at   TEXT,
    UNIQUE (order_id, run_number)
);
CREATE INDEX IF NOT EXISTS ix_drip_runs_due ON drip_runs(started_at, scheduled_at);
"""

# Version 12 records which customer API key placed an order, so the API
# dashboard can show per-key usage and spend. Website orders keep NULL.
# Additive only: ``orders`` gains one nullable column and one index.
_DDL_V12 = """
ALTER TABLE orders ADD COLUMN api_key_id INTEGER NULL REFERENCES api_keys(id);
CREATE INDEX IF NOT EXISTS ix_orders_api_key ON orders(api_key_id, id);
"""

# Version 13 adds the admin-managed payment methods and links a deposit request
# to one. ``kind='gateway'`` is stored but can never be enabled: no payment
# gateway adapter exists yet, so only ``manual`` methods can be offered.
# ``deposit_requests`` gains columns only; existing rows are numbered "F-…" so
# every request has a stable customer-facing id from here on.
_DDL_V13 = """
CREATE TABLE IF NOT EXISTS payment_methods (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    code         TEXT NOT NULL UNIQUE,
    name         TEXT NOT NULL,
    description  TEXT,
    icon         TEXT,
    kind         TEXT NOT NULL CHECK (kind IN ('manual', 'gateway')),
    min_cents    INTEGER NOT NULL CHECK (min_cents >= 1),
    bonus_bps    INTEGER NOT NULL DEFAULT 0 CHECK (bonus_bps BETWEEN 0 AND 2000),
    instructions TEXT,
    enabled      INTEGER NOT NULL DEFAULT 0,
    sort_order   INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

INSERT OR IGNORE INTO payment_methods (code, name, description, icon, kind,
    min_cents, bonus_bps, instructions, enabled, sort_order, created_at, updated_at)
VALUES ('bank_transfer', 'Bank transfer', 'Checked by our team before it is added',
    'fa-solid fa-building-columns', 'manual', 2500, 0,
    'The admin has not added bank details yet.', 0, 0,
    strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));

ALTER TABLE deposit_requests ADD COLUMN public_id TEXT;
ALTER TABLE deposit_requests ADD COLUMN method_code TEXT;
ALTER TABLE deposit_requests ADD COLUMN bonus_cents INTEGER NOT NULL DEFAULT 0;
UPDATE deposit_requests SET public_id = 'F-' || (10000 + id) WHERE public_id IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_deposit_requests_public_id
    ON deposit_requests(public_id);
CREATE INDEX IF NOT EXISTS ix_deposit_requests_method
    ON deposit_requests(method_code);
"""

# Version 14 indexes the admin support-search paths. ``wallet_transactions``
# and ``orders`` already have a ``created_at`` index from version 7, so only
# the missing ones are added here. Additive only: no row changes.
_DDL_V14 = """
CREATE INDEX IF NOT EXISTS ix_deposit_requests_user
    ON deposit_requests(user_id, id);
CREATE INDEX IF NOT EXISTS ix_deposit_requests_created_at
    ON deposit_requests(created_at);
CREATE INDEX IF NOT EXISTS ix_orders_provider_ref
    ON orders(provider_ref);
CREATE INDEX IF NOT EXISTS ix_wallet_transactions_kind
    ON wallet_transactions(kind, id);
CREATE INDEX IF NOT EXISTS ix_tickets_created_at
    ON tickets(created_at);
"""

# Ordered (version, DDL) pairs. Never edit an entry once it has shipped: append
# a new version instead so deployed databases can catch up step by step.
_MIGRATIONS: list[tuple[int, str]] = [
    (1, _DDL),
    (2, _DDL_V2),
    (3, _DDL_V3),
    (4, _DDL_V4),
    (5, _DDL_V5),
    (6, _DDL_V6),
    (7, _DDL_V7),
    (8, _DDL_V8),
    (9, _DDL_V9),
    (10, _DDL_V10),
    (11, _DDL_V11),
    (12, _DDL_V12),
    (13, _DDL_V13),
    (14, _DDL_V14),
]


def _split_statements(script: str) -> list[str]:
    """Split a DDL script into single statements.

    ``executescript`` implicitly commits a pending transaction, which would
    defeat the ``BEGIN IMMEDIATE`` wrapper, so migrations are executed one
    statement at a time inside :meth:`Database.transaction`.
    """
    return [statement.strip() for statement in script.split(";") if statement.strip()]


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
    ("ig_post_views", "instagram", "post", "view", "Instagram Post Views",
     "Views delivered to an Instagram feed post.", 100, 500_000, 8, "manual"),
    # Reels resolve as POST with ``extra["format"] == "reel"``, so the existing
    # Instagram parser already covers this service without a resolver change.
    ("ig_reels_views", "instagram", "post", "view", "Instagram Reels Views",
     "Views delivered to an Instagram reel.", 250, 1_000_000, 9, "manual"),
    ("tt_likes", "tiktok", "video", "like", "TikTok Likes",
     "Likes delivered to a TikTok video.", 250, 500_000, 60, "manual"),
    ("yt_views", "youtube", "video", "view", "YouTube Views",
     "Views delivered to a YouTube video.", 1_000, 1_000_000, 8, "manual"),
    ("sc_followers", "snapchat", "profile", "follow", "Snapchat Followers",
     "Followers delivered to a Snapchat profile.", 100, 100_000, 150, "manual"),
    ("sc_story_views", "snapchat", "profile", "view", "Snapchat Story Views",
     "Views delivered to a Snapchat story.", 250, 1_000_000, 25, "manual"),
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
        current = await self._current_version()
        for version, ddl in _MIGRATIONS:
            if version <= current:
                continue
            async with self.transaction() as conn:
                for statement in _split_statements(ddl):
                    await conn.execute(statement)
                await conn.execute(
                    "INSERT OR IGNORE INTO schema_version (version, applied_at)"
                    " VALUES (?, ?)",
                    (version, iso()),
                )
            current = version
        await self._seed()

    async def _current_version(self) -> int:
        """Highest applied migration, or ``0`` on a database without a schema."""
        table = await self.fetchone(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'schema_version'"
        )
        if table is None:
            return 0
        row = await self.fetchone("SELECT MAX(version) AS v FROM schema_version")
        return int(row["v"]) if row and row["v"] is not None else 0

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
            # Fresh installs seed after migration v4 ran, so give the seeded
            # rows their customer-facing number here as well (without risking a
            # collision with numbers already handed out by a provider sync).
            async with conn.execute(
                "SELECT rowid AS rid FROM services WHERE public_id IS NULL ORDER BY rowid"
            ) as cur:
                unnumbered = await cur.fetchall()
            if unnumbered:
                async with conn.execute(
                    "SELECT COALESCE(MAX(public_id), 1000) AS current FROM services"
                ) as cur:
                    current = await cur.fetchone()
                next_number = int(current["current"] or 1000) + 1
                for row in unnumbered:
                    await conn.execute(
                        "UPDATE services SET public_id = ? WHERE rowid = ?",
                        (next_number, row["rid"]),
                    )
                    next_number += 1

    # -- catalog helpers ---------------------------------------------------
    async def get_service(self, code: str) -> aiosqlite.Row | None:
        return await self.fetchone("SELECT * FROM services WHERE code = ?", (code,))

    async def list_services(self, enabled_only: bool = True) -> list[aiosqlite.Row]:
        sql = "SELECT * FROM services"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY platform, target_kind, code"
        return await self.fetchall(sql)

    async def list_catalog(
        self,
        *,
        platform: str | None = None,
        category_id: int | None = None,
        search: str | None = None,
        tag: str | None = None,
    ) -> list[aiosqlite.Row]:
        """Enabled services plus their category name, filtered for the storefront."""
        clauses = ["s.enabled = 1"]
        params: list[Any] = []
        if platform:
            clauses.append("s.platform = ?")
            params.append(platform)
        if category_id is not None:
            clauses.append("s.category_id = ?")
            params.append(category_id)
        term = (search or "").strip()
        if term:
            like = f"%{term}%"
            clauses.append("(s.name LIKE ? OR CAST(s.public_id AS TEXT) LIKE ?)")
            params.extend([like, like])
        tag_term = (tag or "").strip()
        if tag_term:
            clauses.append("s.tags LIKE ?")
            params.append(f"%{tag_term}%")
        return await self.fetchall(
            "SELECT s.*, c.name AS category_name FROM services s"
            " LEFT JOIN categories c ON c.id = s.category_id"
            f" WHERE {' AND '.join(clauses)}"
            " ORDER BY s.sort_order, s.platform, s.code",
            params,
        )

    async def list_price_rules(self, enabled_only: bool = True) -> list[aiosqlite.Row]:
        sql = "SELECT * FROM price_rules"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY id"
        return await self.fetchall(sql)

    async def get_provider(self, code: str) -> aiosqlite.Row | None:
        return await self.fetchone("SELECT * FROM providers WHERE code = ?", (code,))

    async def list_providers(self) -> list[aiosqlite.Row]:
        return await self.fetchall("SELECT * FROM providers ORDER BY code")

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

    async def prune_audit(self, older_than_days: int = 90) -> int:
        """Delete audit rows older than N days; returns rows removed.

        Not scheduled automatically: task 13 wires this into the job runner.
        """
        cutoff = iso(utc_now() - timedelta(days=older_than_days))
        async with self.transaction() as conn:
            cur = await conn.execute(
                "DELETE FROM audit_log WHERE at < ?", (cutoff,)
            )
            return cur.rowcount or 0
