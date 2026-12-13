"""Payment methods and deposit requests with a method, reference and bonus.

The seed row (``bank_transfer``) is deliberately disabled: an operator has to
fill in real bank details and enable it. Gateway methods can be saved but never
enabled because no payment-gateway adapter exists yet.
"""

from __future__ import annotations

import re
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import create_app
from app.config import Settings
from app.db import Database, _MIGRATIONS, _split_statements
from app.util import iso
from tests.support import execute, fetchone, fund, signup, signup_admin, user_id

_PUBLIC_ID = re.compile(r"^F-\d+$")


class PaymentMethodApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "panel.db"
        self.settings = Settings(
            database_path=self.db_path,
            embed_worker=False,
            run_scheduler=False,
            allow_url_expansion=False,
            log_level="WARNING",
        )
        self.app = create_app(self.settings)
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.client.cookies.clear()

        self.tokens: dict[str, str] = {}
        self.tokens["admin"] = signup_admin(self.client, self.db_path, username="admin")["token"]
        self.tokens["alice"] = signup(self.client, username="alice")["token"]
        fund(self.db_path, "alice", 1_000_000)
        self.admin_id = user_id(self.db_path, "admin")
        self.alice_id = user_id(self.db_path, "alice")

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self._tmp.cleanup()

    # -- helpers -----------------------------------------------------------
    def auth(self, who: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.tokens[who]}"}

    def get(self, who: str, url: str, **kwargs):
        return self.client.get(url, headers=self.auth(who), **kwargs)

    def post(self, who: str, url: str, **kwargs):
        return self.client.post(url, headers=self.auth(who), **kwargs)

    def patch(self, who: str, url: str, **kwargs):
        return self.client.patch(url, headers=self.auth(who), **kwargs)

    def rows(self, statement: str, params: tuple = ()):
        connection = sqlite3.connect(str(self.db_path))
        connection.row_factory = sqlite3.Row
        try:
            return connection.execute(statement, params).fetchall()
        finally:
            connection.close()

    def count(self, statement: str, params: tuple = ()) -> int:
        return int(self.rows(statement, params)[0]["n"])

    def balance(self, username: str = "alice") -> int:
        row = fetchone(
            self.db_path, "SELECT balance_cents FROM users WHERE username = ?", (username,)
        )
        assert row is not None
        return int(row["balance_cents"])

    def audit_rows(self, where: str = "1 = 1", params: tuple = ()):
        return self.rows(f"SELECT * FROM audit_log WHERE {where} ORDER BY id", params)

    def create_method(self, *, code: str = "bank_x", name: str = "Bank transfer",
                      kind: str = "manual", min_cents: int = 100,
                      bonus_bps: int = 0, enabled: bool = True, **extra):
        body = {
            "code": code,
            "name": name,
            "description": "Checked by our team before it is added",
            "icon": "fa-solid fa-building-columns",
            "kind": kind,
            "min_cents": min_cents,
            "bonus_bps": bonus_bps,
            "instructions": "Bank: MSTAR\nAccount: 000-000",
            "enabled": enabled,
            "sort_order": 0,
        }
        body.update(extra)
        return self.post("admin", "/admin/payment-methods", json=body)

    def deposit(self, **overrides):
        body = {"amount_cents": 5000, "method_code": "bank_x"}
        body.update(overrides)
        return self.post("alice", "/me/deposits", json=body)

    # -- customer API -------------------------------------------------------
    def test_disabled_method_is_rejected(self) -> None:
        # The seeded bank transfer exists but starts disabled.
        self.assertEqual(self.get("alice", "/me/payment-methods").json(), [])

        response = self.deposit(method_code="bank_transfer")
        self.assertEqual(response.status_code, 422, response.text)
        self.assertIn("not available", response.json()["detail"])
        self.assertEqual(
            self.count("SELECT COUNT(*) AS n FROM deposit_requests"), 0
        )

    def test_customer_lists_only_enabled_methods_in_sort_order(self) -> None:
        self.assertEqual(self.create_method(code="manual_b", name="Method B", sort_order=2).status_code, 201)
        self.assertEqual(self.create_method(code="manual_a", name="Method A", sort_order=1).status_code, 201)
        self.assertEqual(
            self.create_method(code="later", name="Later", kind="gateway", enabled=False).status_code,
            201,
        )

        response = self.get("alice", "/me/payment-methods")
        self.assertEqual(response.status_code, 200, response.text)
        methods = response.json()
        self.assertEqual([item["code"] for item in methods], ["manual_a", "manual_b"])
        self.assertEqual(
            set(methods[0]),
            {"code", "name", "description", "icon", "kind", "min_cents",
             "bonus_bps", "instructions"},
        )
        self.assertEqual(methods[0]["kind"], "manual")

    def test_per_method_minimum_and_global_minimum(self) -> None:
        self.assertEqual(self.create_method(min_cents=2500).status_code, 201)

        below_method = self.deposit(amount_cents=2000)
        self.assertEqual(below_method.status_code, 422, below_method.text)
        self.assertIn("2500", below_method.json()["detail"])

        below_global = self.deposit(amount_cents=50)
        self.assertEqual(below_global.status_code, 422, below_global.text)

        at_minimum = self.deposit(amount_cents=2500, reference="TX-9")
        self.assertEqual(at_minimum.status_code, 201, at_minimum.text)
        body = at_minimum.json()
        self.assertEqual(body["method_code"], "bank_x")
        self.assertEqual(body["method"], "Bank transfer")
        self.assertEqual(body["bonus_cents"], 0)
        self.assertRegex(body["public_id"], _PUBLIC_ID)

        unknown = self.deposit(method_code="does_not_exist")
        self.assertEqual(unknown.status_code, 422, unknown.text)
        self.assertIn("unknown", unknown.json()["detail"])

    def test_public_id_is_sequential(self) -> None:
        self.assertEqual(self.create_method().status_code, 201)
        first = self.deposit(amount_cents=1000).json()
        second = self.deposit(amount_cents=1000).json()
        self.assertRegex(first["public_id"], _PUBLIC_ID)
        self.assertRegex(second["public_id"], _PUBLIC_ID)
        self.assertEqual(
            int(second["public_id"][2:]), int(first["public_id"][2:]) + 1
        )

    def test_legacy_deposit_without_method_code_still_works(self) -> None:
        response = self.post(
            "alice",
            "/me/deposits",
            json={"amount_cents": 500, "method": "bank transfer", "reference": "OLD-1"},
        )
        self.assertEqual(response.status_code, 201, response.text)
        body = response.json()
        self.assertIsNone(body["method_code"])
        self.assertEqual(body["method"], "bank transfer")
        self.assertRegex(body["public_id"], _PUBLIC_ID)

        listed = self.get("alice", "/me/deposits").json()
        self.assertEqual(listed[0]["public_id"], body["public_id"])
        self.assertEqual(listed[0]["bonus_cents"], 0)
        self.assertIn("method_code", listed[0])

        missing = self.post("alice", "/me/deposits", json={"amount_cents": 500})
        self.assertEqual(missing.status_code, 422, missing.text)

    # -- gateway methods ----------------------------------------------------
    def test_gateway_method_cannot_be_used_or_enabled(self) -> None:
        enabled = self.create_method(
            code="card_gateway", name="Card", kind="gateway", enabled=True
        )
        self.assertEqual(enabled.status_code, 409, enabled.text)
        self.assertEqual(enabled.json()["detail"], "No payment gateway is connected yet")

        saved = self.create_method(
            code="card_gateway", name="Card", kind="gateway", enabled=False
        )
        self.assertEqual(saved.status_code, 201, saved.text)
        self.assertFalse(saved.json()["enabled"])

        patch = self.patch(
            "admin", "/admin/payment-methods/card_gateway", json={"enabled": True}
        )
        self.assertEqual(patch.status_code, 409, patch.text)
        self.assertEqual(patch.json()["detail"], "No payment gateway is connected yet")

        # Simulate a row that was enabled before the guard existed: the customer
        # API still refuses to use it.
        execute(self.db_path, "UPDATE payment_methods SET enabled = 1 WHERE code = ?",
                ("card_gateway",))
        used = self.deposit(method_code="card_gateway")
        self.assertEqual(used.status_code, 422, used.text)
        self.assertEqual(
            used.json()["detail"], "This payment method is not available yet"
        )

        # Switching an enabled manual method to gateway is refused too.
        self.assertEqual(self.create_method().status_code, 201)
        switched = self.patch(
            "admin", "/admin/payment-methods/bank_x", json={"kind": "gateway"}
        )
        self.assertEqual(switched.status_code, 409, switched.text)

    # -- bonus on approval --------------------------------------------------
    def test_bonus_is_added_once_in_the_approval_transaction(self) -> None:
        self.assertEqual(self.create_method(bonus_bps=500).status_code, 201)
        created = self.deposit(amount_cents=5000)
        self.assertEqual(created.status_code, 201, created.text)
        deposit_row = created.json()
        public_id = deposit_row["public_id"]
        deposit_id = deposit_row["id"]
        before_balance = self.balance()
        before_rows = self.count("SELECT COUNT(*) AS n FROM wallet_transactions")

        # The percentage is read when the operator approves, not when the
        # customer sent the request.
        changed = self.patch(
            "admin", "/admin/payment-methods/bank_x", json={"bonus_bps": 1000}
        )
        self.assertEqual(changed.status_code, 200, changed.text)

        approved = self.post("admin", f"/admin/deposits/{deposit_id}/approve")
        self.assertEqual(approved.status_code, 200, approved.text)
        body = approved.json()
        self.assertEqual(body["bonus_cents"], 500)  # floor(5000 * 1000 / 10000)
        self.assertEqual(body["public_id"], public_id)
        self.assertEqual(self.balance(), before_balance + 5500)

        new_rows = self.rows(
            "SELECT * FROM wallet_transactions ORDER BY id LIMIT -1 OFFSET ?",
            (before_rows,),
        )
        self.assertEqual(len(new_rows), 2)
        self.assertEqual([row["kind"] for row in new_rows], ["deposit", "deposit"])
        self.assertEqual([row["amount_cents"] for row in new_rows], [5000, 500])
        self.assertEqual(new_rows[1]["note"], f"Bonus for deposit {public_id}")
        self.assertEqual(int(new_rows[1]["balance_after_cents"]), self.balance())

        stored = fetchone(
            self.db_path, "SELECT * FROM deposit_requests WHERE id = ?", (deposit_id,)
        )
        self.assertEqual(stored["bonus_cents"], 500)
        self.assertEqual(stored["status"], "approved")

        mine = self.get("alice", "/me/deposits").json()[0]
        self.assertEqual(mine["status"], "approved")
        self.assertEqual(mine["bonus_cents"], 500)

        # Approving a second time adds nothing.
        again = self.post("admin", f"/admin/deposits/{deposit_id}/approve")
        self.assertEqual(again.status_code, 409, again.text)
        self.assertEqual(self.balance(), before_balance + 5500)
        self.assertEqual(
            self.count("SELECT COUNT(*) AS n FROM wallet_transactions"), before_rows + 2
        )

        admin_list = self.get("admin", "/admin/deposits").json()["deposits"]
        row = [item for item in admin_list if item["id"] == deposit_id][0]
        self.assertEqual(row["public_id"], public_id)
        self.assertEqual(row["method"], "Bank transfer")
        self.assertEqual(row["bonus_cents"], 500)

    # -- admin routes -------------------------------------------------------
    def test_admin_payment_method_crud_and_audit(self) -> None:
        created = self.create_method(
            code="bank_x", name="Bank transfer", min_cents=2500, bonus_bps=250,
            sort_order=7,
        )
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(
            created.json(),
            {
                "id": created.json()["id"],
                "code": "bank_x",
                "name": "Bank transfer",
                "description": "Checked by our team before it is added",
                "icon": "fa-solid fa-building-columns",
                "kind": "manual",
                "min_cents": 2500,
                "bonus_bps": 250,
                "instructions": "Bank: MSTAR\nAccount: 000-000",
                "enabled": True,
                "sort_order": 7,
                "created_at": created.json()["created_at"],
                "updated_at": created.json()["updated_at"],
            },
        )

        patched = self.patch(
            "admin",
            "/admin/payment-methods/bank_x",
            json={
                "name": "Wire transfer",
                "description": None,
                "min_cents": 3000,
                "bonus_bps": 0,
                "instructions": "New details",
                "enabled": False,
                "sort_order": 1,
            },
        )
        self.assertEqual(patched.status_code, 200, patched.text)
        body = patched.json()
        self.assertEqual(body["name"], "Wire transfer")
        self.assertIsNone(body["description"])
        self.assertEqual(body["min_cents"], 3000)
        self.assertFalse(body["enabled"])
        self.assertEqual(body["sort_order"], 1)

        listing = self.get("admin", "/admin/payment-methods").json()
        self.assertEqual([item["code"] for item in listing], ["bank_transfer", "bank_x"])

        create_audit = self.audit_rows("action = 'payment_method.create'")
        update_audit = self.audit_rows("action = 'payment_method.update'")
        self.assertEqual(len(create_audit), 1)
        self.assertEqual(len(update_audit), 1)
        self.assertEqual(create_audit[0]["entity_type"], "payment_method")
        self.assertEqual(create_audit[0]["entity_id"], "bank_x")
        self.assertEqual(create_audit[0]["actor_label"], "admin")
        self.assertEqual(update_audit[0]["entity_id"], "bank_x")
        self.assertEqual(update_audit[0]["actor_label"], "admin")

        duplicate = self.create_method(code="bank_x", name="Again")
        self.assertEqual(duplicate.status_code, 409, duplicate.text)

        missing = self.patch(
            "admin", "/admin/payment-methods/nope", json={"enabled": True}
        )
        self.assertEqual(missing.status_code, 404, missing.text)

        invalid = self.patch(
            "admin", "/admin/payment-methods/bank_x", json={"name": None}
        )
        self.assertEqual(invalid.status_code, 422, invalid.text)

        # There is no delete: the method is disabled instead.
        for path, operations in self.app.openapi()["paths"].items():
            if path.startswith("/admin/payment-methods"):
                self.assertNotIn("delete", operations)

    def test_customers_cannot_reach_admin_payment_routes(self) -> None:
        self.assertEqual(self.get("alice", "/admin/payment-methods").status_code, 403)
        self.assertEqual(
            self.post(
                "alice",
                "/admin/payment-methods",
                json={"code": "x", "name": "X", "kind": "manual", "min_cents": 100},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.patch(
                "alice",
                "/admin/payment-methods/bank_transfer",
                json={"enabled": True},
            ).status_code,
            403,
        )
        self.client.cookies.clear()
        self.assertEqual(self.client.get("/me/payment-methods").status_code, 401)


    def test_payment_method_code_cannot_be_renamed(self) -> None:
        response = self.patch(
            "admin", "/admin/payment-methods/bank_transfer", json={"code": "bank2"}
        )
        self.assertEqual(response.status_code, 422, response.text)
        same = self.patch(
            "admin",
            "/admin/payment-methods/bank_transfer",
            json={"code": "bank_transfer", "name": "Bank"},
        )
        self.assertEqual(same.status_code, 200, same.text)
        self.assertEqual(same.json()["code"], "bank_transfer")


class DepositBackfillTests(unittest.IsolatedAsyncioTestCase):
    """Existing deposit rows get an ``F-`` id when migration 13 runs."""

    async def test_existing_deposits_are_numbered(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "old.db"
            db = Database(db_path)
            await db.connect()
            try:
                # Build the schema as it was before version 13.
                for version, ddl in _MIGRATIONS:
                    if version > 12:
                        break
                    async with db.transaction() as conn:
                        for statement in _split_statements(ddl):
                            await conn.execute(statement)
                        await conn.execute(
                            "INSERT OR IGNORE INTO schema_version (version, applied_at)"
                            " VALUES (?, ?)",
                            (version, iso()),
                        )
                user_id = await db.execute(
                    "INSERT INTO users (public_id, username, email, password_hash,"
                    " balance_cents, created_at, updated_at)"
                    " VALUES ('u-1', 'alice', 'alice@example.com', 'hash', 0, ?, ?)",
                    (iso(), iso()),
                )
                deposit_id = await db.execute(
                    "INSERT INTO deposit_requests (user_id, amount_cents, method,"
                    " reference, status, created_at)"
                    " VALUES (?, 500, 'bank transfer', 'OLD-1', 'pending', ?)",
                    (user_id, iso()),
                )

                await db.migrate()

                row = await db.fetchone(
                    "SELECT * FROM deposit_requests WHERE id = ?", (deposit_id,)
                )
                assert row is not None
                self.assertEqual(row["public_id"], f"F-{10000 + deposit_id}")
                self.assertIsNone(row["method_code"])
                self.assertEqual(row["bonus_cents"], 0)
                self.assertEqual(row["method"], "bank transfer")
                seed = await db.fetchone(
                    "SELECT * FROM payment_methods WHERE code = 'bank_transfer'"
                )
                assert seed is not None
                self.assertEqual(seed["kind"], "manual")
                self.assertEqual(seed["min_cents"], 2500)
                self.assertEqual(seed["bonus_bps"], 0)
                self.assertEqual(int(seed["enabled"]), 0)
                self.assertEqual(
                    seed["instructions"], "The admin has not added bank details yet."
                )
            finally:
                await db.close()


if __name__ == "__main__":
    unittest.main()
