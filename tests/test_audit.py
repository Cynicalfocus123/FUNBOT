"""Audit trail: wallet/order/auth events, redaction, filters and the admin API."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import create_app
from app.audit import record as audit_record
from app.audit import redact
from app.config import Settings
from app.db import Database
from app.util import iso, utc_now
from tests.support import PASSWORD, fund, promote, signup, user_id

_ORDER_BODY = {
    "service_code": "ig_followers",
    "target": "https://www.instagram.com/some.user/",
    "quantity": 250,
}
_ORDER_COST = 30


async def _seed_audit_rows(db_path: Path) -> None:
    db = Database(str(db_path))
    await db.connect()
    try:
        async with db.transaction() as conn:
            await audit_record(
                conn,
                actor="alice",
                action="widget.create",
                entity_type="widget",
                entity_id="w-1",
                after={"ok": True},
            )
            await audit_record(
                conn,
                actor="system",
                action="gadget.update",
                entity_type="gadget",
                entity_id="g-1",
            )
            await audit_record(
                conn,
                actor="admin-key",
                action="sprocket.delete",
                entity_type="sprocket",
                entity_id="s-1",
                before={"secret": "s3cr3t", "nested": {"token": "t0k3n", "keep": 1}},
            )
    finally:
        await db.close()


async def _record_with_secrets(db_path: Path) -> None:
    db = Database(str(db_path))
    await db.connect()
    try:
        async with db.transaction() as conn:
            await audit_record(
                conn,
                actor=None,
                action="user.ban",
                entity_type="user",
                entity_id="u-x",
                before={
                    "password": "plain",
                    "nested": {
                        "password_hash": "hash",
                        "token": "tok",
                        "api_key": "key",
                        "secret": "sec",
                        "key": "k",
                        "keep": "visible",
                    },
                },
                after=[{"token": "tok2", "name": "visible"}],
            )
    finally:
        await db.close()


class AuditEventTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "panel.db"
        self.settings = Settings(
            database_path=self.db_path,
            embed_worker=False,
            allow_url_expansion=False,
            log_level="WARNING",
        )
        self.app = create_app(self.settings)
        self.client = TestClient(self.app)
        self.client.__enter__()
        signup(self.client, username="alice")
        self.alice_id = user_id(self.db_path, "alice")
        fund(self.db_path, "alice", 1_000_000)

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self._tmp.cleanup()

    def audit_rows(self, where: str = "1 = 1", params: tuple = ()):
        connection = sqlite3.connect(str(self.db_path))
        connection.row_factory = sqlite3.Row
        try:
            return connection.execute(
                f"SELECT * FROM audit_log WHERE {where} ORDER BY id", params
            ).fetchall()
        finally:
            connection.close()

    def test_order_charge_creates_wallet_and_audit_rows(self) -> None:
        response = self.client.post("/orders", json=_ORDER_BODY)
        self.assertEqual(response.status_code, 202, response.text)
        public_id = response.json()["id"]

        charge_rows = self.audit_rows("action = ?", ("wallet.order_charge",))
        self.assertEqual(len(charge_rows), 1)
        row = charge_rows[0]
        self.assertEqual(row["entity_type"], "user")
        self.assertEqual(row["entity_id"], str(self.alice_id))
        self.assertEqual(row["actor_label"], "system")

        before = json.loads(row["before_json"])
        after = json.loads(row["after_json"])
        self.assertEqual(after["amount_cents"], -_ORDER_COST)
        self.assertEqual(after["balance_cents"], before["balance_cents"] - _ORDER_COST)

        order_row = self.audit_rows(
            "action = ? AND entity_id = ?", ("order.status", public_id)
        )
        self.assertEqual(order_row, [])

        wallet = sqlite3.connect(str(self.db_path))
        try:
            wallet.row_factory = sqlite3.Row
            journal = wallet.execute(
                "SELECT * FROM wallet_transactions WHERE order_id IS NOT NULL"
                " ORDER BY id DESC LIMIT 1"
            ).fetchone()
            self.assertEqual(journal["kind"], "order_charge")
            self.assertEqual(journal["amount_cents"], -_ORDER_COST)
        finally:
            wallet.close()

    def test_cancel_audits_refund_and_status_change(self) -> None:
        created = self.client.post("/orders", json=_ORDER_BODY)
        public_id = created.json()["id"]

        cancelled = self.client.post(f"/me/orders/{public_id}/cancel")
        self.assertEqual(cancelled.status_code, 200, cancelled.text)

        refunds = self.audit_rows("action = ?", ("wallet.refund",))
        self.assertEqual(len(refunds), 1)
        self.assertEqual(json.loads(refunds[0]["after_json"])["amount_cents"], _ORDER_COST)

        status_rows = self.audit_rows(
            "action = ? AND entity_id = ?", ("order.status", public_id)
        )
        self.assertEqual(len(status_rows), 1)
        self.assertEqual(json.loads(status_rows[0]["before_json"]), {"status": "pending"})
        self.assertEqual(json.loads(status_rows[0]["after_json"]), {"status": "cancelled"})
        self.assertEqual(status_rows[0]["actor_label"], "alice")

    def test_signup_login_logout_are_audited(self) -> None:
        self.assertEqual(len(self.audit_rows("action = ?", ("user.signup",))), 1)

        login = self.client.post(
            "/auth/login", json={"identity": "alice", "password": PASSWORD}
        )
        self.assertEqual(login.status_code, 200, login.text)
        login_rows = self.audit_rows("action = ?", ("user.login",))
        self.assertEqual(len(login_rows), 1)
        self.assertEqual(login_rows[0]["actor_label"], "alice")

        logout = self.client.post("/auth/logout")
        self.assertEqual(logout.status_code, 200, logout.text)
        logout_rows = self.audit_rows("action = ?", ("user.logout",))
        self.assertEqual(len(logout_rows), 1)
        self.assertEqual(logout_rows[0]["actor_label"], "alice")

    def test_non_admin_gets_403_on_admin_audit(self) -> None:
        forbidden = self.client.get("/admin/audit")
        self.assertEqual(forbidden.status_code, 403, forbidden.text)

        promote(self.db_path, "alice")
        allowed = self.client.get("/admin/audit")
        self.assertEqual(allowed.status_code, 200, allowed.text)
        self.assertIsInstance(allowed.json(), list)
        self.assertTrue(allowed.json())

        self.client.cookies.clear()
        self.assertEqual(self.client.get("/admin/audit").status_code, 401)

    def test_admin_audit_filters(self) -> None:
        asyncio.run(_seed_audit_rows(self.db_path))
        promote(self.db_path, "alice")

        def get(**params):
            response = self.client.get("/admin/audit", params=params)
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()

        only_widgets = get(entity_type="widget")
        self.assertEqual([row["entity_id"] for row in only_widgets], ["w-1"])

        by_entity = get(entity_id="g-1")
        self.assertEqual([row["action"] for row in by_entity], ["gadget.update"])

        by_actor = get(actor="admin-key")
        self.assertEqual([row["action"] for row in by_actor], ["sprocket.delete"])

        by_action = get(action="widget.create")
        self.assertEqual(len(by_action), 1)

        now = utc_now()
        window = get(
            action="widget.create",
            **{
                "from": iso(now - timedelta(hours=1)),
                "to": iso(now + timedelta(hours=1)),
            },
        )
        self.assertEqual(len(window), 1)

        future = get(
            action="widget.create", **{"from": iso(now + timedelta(hours=1))}
        )
        self.assertEqual(future, [])

        newest = get()
        keys = [(row["at"], row["id"]) for row in newest]
        self.assertEqual(keys, sorted(keys, reverse=True))

    def test_redaction_removes_nested_secrets(self) -> None:
        cleaned = redact(
            {
                "username": "alice",
                "password": "plain",
                "nested": {
                    "password_hash": "hash",
                    "token": "tok",
                    "api_key": "key",
                    "secret": "sec",
                    "key": "k",
                    "keep": 1,
                },
                "items": [{"token": "tok2", "name": "visible"}],
            }
        )
        self.assertEqual(
            cleaned,
            {
                "username": "alice",
                "nested": {"keep": 1},
                "items": [{"name": "visible"}],
            },
        )

    def test_record_redacts_secrets_in_snapshots(self) -> None:
        asyncio.run(_record_with_secrets(self.db_path))
        rows = self.audit_rows("action = ?", ("user.ban",))
        self.assertEqual(len(rows), 1)
        before = json.loads(rows[0]["before_json"])
        after = json.loads(rows[0]["after_json"])
        self.assertEqual(before, {"nested": {"keep": "visible"}})
        self.assertEqual(after, [{"name": "visible"}])
        self.assertNotIn("secret", rows[0]["before_json"])
        self.assertNotIn("token", rows[0]["before_json"])

    def test_prune_audit_removes_old_rows(self) -> None:
        connection = sqlite3.connect(str(self.db_path))
        try:
            connection.execute(
                "INSERT INTO audit_log (at, actor_label, action, entity_type, entity_id)"
                " VALUES ('2000-01-01T00:00:00.000+00:00', 'system', 'old.action',"
                " 'thing', '1')"
            )
            connection.commit()
        finally:
            connection.close()

        removed = asyncio.run(self._prune())
        self.assertEqual(removed, 1)
        self.assertEqual(self.audit_rows("action = ?", ("old.action",)), [])

    async def _prune(self) -> int:
        db = Database(str(self.db_path))
        await db.connect()
        try:
            return await db.prune_audit(older_than_days=1)
        finally:
            await db.close()


class AuditRollbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_rolled_back_transaction_leaves_no_audit_row(self) -> None:
        db = Database(":memory:")
        await db.migrate()
        try:
            with self.assertRaises(RuntimeError):
                async with db.transaction() as conn:
                    await audit_record(
                        conn,
                        actor="system",
                        action="thing.create",
                        entity_type="thing",
                        entity_id="1",
                        after={"ok": True},
                    )
                    raise RuntimeError("boom")

            row = await db.fetchone("SELECT COUNT(*) AS n FROM audit_log")
            self.assertEqual(row["n"], 0)
        finally:
            await db.close()


if __name__ == "__main__":
    unittest.main()
