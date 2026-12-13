"""Versioned migrations: fresh install, v1 -> v2 upgrade, idempotency, constraints."""

from __future__ import annotations

import sqlite3
import unittest

from app.db import Database, _DDL, _MIGRATIONS
from app.models import Role, User, UserStatus, WalletKind, WalletTransaction
from app.util import iso

_LATEST_VERSION = _MIGRATIONS[-1][0]
#: Every version that a fresh database must apply, in order.
_ALL_VERSIONS = [version for version, _ in _MIGRATIONS]


async def _table_columns(db: Database, table: str) -> set[str]:
    rows = await db.fetchall(f"PRAGMA table_info({table})")
    return {row["name"] for row in rows}


async def _index_columns(db: Database, index: str) -> list[str]:
    rows = await db.fetchall(f"PRAGMA index_info({index})")
    return [row["name"] for row in rows]


async def _applied_versions(db: Database) -> list[int]:
    rows = await db.fetchall("SELECT version FROM schema_version ORDER BY version")
    return [row["version"] for row in rows]


async def _insert_user(
    db: Database,
    *,
    public_id: str = "u-1",
    username: str = "alice",
    email: str = "alice@example.com",
    balance_cents: int = 0,
) -> int:
    return await db.execute(
        "INSERT INTO users (public_id, username, email, password_hash, balance_cents,"
        " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (public_id, username, email, "argon2-hash", balance_cents, iso(), iso()),
    )


class MigrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_fresh_database_reaches_latest_version(self) -> None:
        db = Database(":memory:")
        self.addAsyncCleanup(db.close)
        await db.migrate()

        self.assertEqual(await _applied_versions(db), _ALL_VERSIONS)
        row = await db.fetchone("SELECT MAX(version) AS v FROM schema_version")
        self.assertEqual(row["v"], _LATEST_VERSION)

        tables = {
            r["name"]
            for r in await db.fetchall("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        for table in ("users", "sessions", "wallet_transactions", "deposit_requests",
                      "audit_log", "categories", "price_rules", "refill_requests"):
            self.assertIn(table, tables)

        self.assertEqual(
            await _table_columns(db, "users"),
            {
                "id", "public_id", "username", "email", "password_hash", "role",
                "status", "balance_cents", "referral_code", "referred_by",
                "created_at", "updated_at", "last_login_at",
            },
        )
        self.assertEqual(
            await _table_columns(db, "sessions"),
            {"token_hash", "user_id", "created_at", "expires_at", "ip", "user_agent"},
        )
        self.assertEqual(
            await _table_columns(db, "wallet_transactions"),
            {
                "id", "user_id", "kind", "amount_cents", "balance_after_cents",
                "order_id", "note", "created_by", "created_at",
            },
        )
        self.assertEqual(
            await _table_columns(db, "deposit_requests"),
            {
                "id", "user_id", "amount_cents", "method", "reference", "status",
                "created_at", "decided_at", "decided_by", "note", "public_id",
                "method_code", "bonus_cents",
            },
        )
        self.assertEqual(
            await _table_columns(db, "audit_log"),
            {
                "id", "at", "actor_user_id", "actor_label", "action", "entity_type",
                "entity_id", "before_json", "after_json", "ip",
            },
        )

        order_columns = await _table_columns(db, "orders")
        for column in ("user_id", "charge_cents", "refunded_cents", "delivered_quantity"):
            self.assertIn(column, order_columns)

        self.assertEqual(await _index_columns(db, "ix_orders_user"), ["user_id", "created_at"])
        self.assertEqual(await _index_columns(db, "ix_sessions_user"), ["user_id"])
        self.assertEqual(
            await _index_columns(db, "ix_wallet_transactions_user"), ["user_id", "id"]
        )
        self.assertEqual(
            await _index_columns(db, "ix_audit_log_entity"),
            ["entity_type", "entity_id"],
        )
        self.assertEqual(await _index_columns(db, "ix_audit_log_at"), ["at"])

    async def test_version1_database_with_order_upgrades(self) -> None:
        db = Database(":memory:")
        self.addAsyncCleanup(db.close)
        await db.connect()
        # Build exactly the version-1 schema, then put one existing order in it.
        await db.conn.executescript(_DDL)

        now = iso()
        await db.execute(
            "INSERT INTO providers (code, name, adapter, base_url, enabled, created_at)"
            " VALUES ('manual', 'Manual', 'manual', NULL, 1, ?)",
            (now,),
        )
        await db.execute(
            "INSERT INTO services (code, platform, target_kind, action, name, description,"
            " min_quantity, max_quantity, price_per_1000_cents, provider_code, enabled,"
            " created_at) VALUES ('ig_followers', 'instagram', 'profile', 'follow',"
            " 'Instagram Followers', '', 1, 1000, 100, 'manual', 1, ?)",
            (now,),
        )
        order_id = await db.execute(
            "INSERT INTO orders (public_id, platform, service_code, target_input,"
            " target_url, target_id, target_kind, quantity, status, max_attempts,"
            " next_attempt_at, created_at, updated_at)"
            " VALUES ('ord-1', 'instagram', 'ig_followers', 'someone',"
            " 'https://www.instagram.com/someone/', 'someone', 'profile', 100,"
            " 'pending', 3, ?, ?, ?)",
            (now, now, now),
        )
        self.assertGreater(order_id, 0)

        await db.migrate()

        self.assertEqual(await _applied_versions(db), _ALL_VERSIONS)

        row = await db.fetchone("SELECT * FROM orders WHERE id = ?", (order_id,))
        self.assertIsNotNone(row)
        self.assertEqual(row["public_id"], "ord-1")
        self.assertEqual(row["quantity"], 100)
        self.assertEqual(row["charge_cents"], 0)
        self.assertEqual(row["refunded_cents"], 0)
        self.assertIsNone(row["user_id"])
        self.assertIsNone(row["delivered_quantity"])

    async def test_version1_marked_as_applied_upgrades_to_two(self) -> None:
        db = Database(":memory:")
        self.addAsyncCleanup(db.close)
        await db.connect()
        await db.conn.executescript(_DDL)
        await db.execute(
            "INSERT INTO schema_version (version, applied_at) VALUES (1, ?)", (iso(),)
        )

        await db.migrate()
        self.assertEqual(await _applied_versions(db), _ALL_VERSIONS)

    async def test_migrate_twice_is_a_noop(self) -> None:
        db = Database(":memory:")
        self.addAsyncCleanup(db.close)
        await db.migrate()
        await db.migrate()
        await db.migrate()

        self.assertEqual(await _applied_versions(db), _ALL_VERSIONS)
        for version, _ in _MIGRATIONS:
            rows = await db.fetchall(
                "SELECT version FROM schema_version WHERE version = ?", (version,)
            )
            self.assertEqual(len(rows), 1)

    async def test_negative_balance_is_rejected(self) -> None:
        db = Database(":memory:")
        self.addAsyncCleanup(db.close)
        await db.migrate()

        with self.assertRaises(sqlite3.IntegrityError):
            await _insert_user(db, public_id="u-neg", username="neg",
                               email="neg@example.com", balance_cents=-1)

        user_id = await _insert_user(db, balance_cents=500)
        user = User.from_row(await db.fetchone("SELECT * FROM users WHERE id = ?", (user_id,)))
        self.assertIs(user.role, Role.CUSTOMER)
        self.assertIs(user.status, UserStatus.ACTIVE)
        self.assertEqual(user.balance_cents, 500)
        self.assertIsNone(user.referral_code)
        self.assertIsNone(user.referred_by)
        self.assertIsNone(user.last_login_at)

        tx_id = await db.execute(
            "INSERT INTO wallet_transactions (user_id, kind, amount_cents,"
            " balance_after_cents, created_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, WalletKind.DEPOSIT.value, 500, 500, iso()),
        )
        tx = WalletTransaction.from_row(
            await db.fetchone("SELECT * FROM wallet_transactions WHERE id = ?", (tx_id,))
        )
        self.assertIs(tx.kind, WalletKind.DEPOSIT)
        self.assertEqual(tx.amount_cents, 500)
        self.assertEqual(tx.balance_after_cents, 500)


if __name__ == "__main__":
    unittest.main()
