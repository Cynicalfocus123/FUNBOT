"""Admin API: users, bans, roles, balances, deposits, catalog, orders, refills.

Every request in this module authenticates with an explicit bearer token so the
same ``TestClient`` can act as an admin and as a customer in turn.
"""

from __future__ import annotations

import json
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import create_app
from app.config import Settings
from tests.support import execute, fetchone, fund, signup, signup_admin, user_id

_ORDER_BODY = {
    "service_code": "ig_followers",
    "target": "https://www.instagram.com/some.user/",
    "quantity": 250,
}
# ig_followers costs 120 cents / 1000 units; 250 units round up to 30 cents.
_ORDER_COST = 30
_ADMIN_KEY = "test-admin-key"


class AdminApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "panel.db"
        self.settings = Settings(
            database_path=self.db_path,
            embed_worker=False,
            allow_url_expansion=False,
            log_level="WARNING",
            admin_api_key=_ADMIN_KEY,
        )
        self.app = create_app(self.settings)
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.client.cookies.clear()

        self.tokens: dict[str, str] = {}
        self.tokens["admin"] = signup_admin(
            self.client, self.db_path, username="admin"
        )["token"]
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

    def balance(self, username: str = "alice") -> int:
        row = fetchone(
            self.db_path, "SELECT balance_cents FROM users WHERE username = ?", (username,)
        )
        assert row is not None
        return int(row["balance_cents"])

    def public_id(self, username: str) -> str:
        row = fetchone(
            self.db_path, "SELECT public_id FROM users WHERE username = ?", (username,)
        )
        assert row is not None
        return row["public_id"]

    def rows(self, statement: str, params: tuple = ()):
        connection = sqlite3.connect(str(self.db_path))
        connection.row_factory = sqlite3.Row
        try:
            return connection.execute(statement, params).fetchall()
        finally:
            connection.close()

    def count(self, statement: str, params: tuple = ()) -> int:
        return int(self.rows(statement, params)[0]["n"])

    def audit_rows(self, where: str = "1 = 1", params: tuple = ()):
        return self.rows(f"SELECT * FROM audit_log WHERE {where} ORDER BY id", params)

    def wallet_rows(self, username: str = "alice"):
        return self.rows(
            "SELECT wt.* FROM wallet_transactions wt JOIN users u ON u.id = wt.user_id"
            " WHERE u.username = ? ORDER BY wt.id",
            (username,),
        )

    def create_order(self, who: str = "alice", **overrides):
        body = dict(_ORDER_BODY)
        body.update(overrides)
        return self.post(who, "/orders", json=body)

    def admin_urls(self) -> list[tuple[str, str]]:
        """Every ``(method, path)`` pair the OpenAPI schema registers under /admin."""
        targets: list[tuple[str, str]] = []
        for path, operations in self.app.openapi()["paths"].items():
            if not path.startswith("/admin"):
                continue
            concrete = re.sub(r"\{[^}]+\}", "item", path)
            for method in operations:
                targets.append((method.upper(), concrete))
        return targets

    # -- 1. access control --------------------------------------------------
    def test_customer_gets_403_on_every_admin_route(self) -> None:
        targets = self.admin_urls()
        self.assertGreaterEqual(len(targets), 25, targets)
        self.assertIn(("GET", "/admin/users"), targets)
        self.assertIn(("POST", "/admin/users/item/balance"), targets)
        for method, path in targets:
            response = self.client.request(method, path, headers=self.auth("alice"))
            self.assertEqual(
                response.status_code,
                403,
                f"{method} {path} -> {response.status_code} {response.text}",
            )

    def test_admin_key_header_authenticates_admin_routes(self) -> None:
        response = self.client.get("/admin/users", headers={"X-Admin-Key": _ADMIN_KEY})
        self.assertEqual(response.status_code, 200, response.text)
        self.client.cookies.clear()
        self.assertEqual(
            self.client.get("/admin/users", headers={"X-Admin-Key": "wrong"}).status_code,
            401,
        )

    # -- 1. users -----------------------------------------------------------
    def test_users_list_and_detail(self) -> None:
        listing = self.get("admin", "/admin/users")
        self.assertEqual(listing.status_code, 200, listing.text)
        by_name = {row["username"]: row for row in listing.json()}
        self.assertIn("alice", by_name)
        alice = by_name["alice"]
        self.assertEqual(alice["public_id"], self.public_id("alice"))
        self.assertEqual(alice["balance_cents"], 1_000_000)
        self.assertEqual(alice["role"], "customer")
        self.assertEqual(alice["status"], "active")
        self.assertEqual(alice["order_count"], 0)
        self.assertEqual(alice["total_spent_cents"], 0)
        for field in ("email", "created_at", "last_login_at"):
            self.assertIn(field, alice)

        created = self.create_order()
        self.assertEqual(created.status_code, 202, created.text)
        public_id = self.public_id("alice")
        detail = self.get("admin", f"/admin/users/{public_id}")
        self.assertEqual(detail.status_code, 200, detail.text)
        body = detail.json()
        self.assertEqual(body["username"], "alice")
        self.assertEqual(body["order_count"], 1)
        self.assertEqual(body["total_spent_cents"], _ORDER_COST)
        self.assertEqual(len(body["orders"]), 1)
        self.assertEqual(body["orders"][0]["public_id"], created.json()["id"])
        self.assertEqual(len(body["wallet_transactions"]), 2)  # funding + order charge

        searched = self.get("admin", "/admin/users?search=ali")
        self.assertEqual([row["username"] for row in searched.json()], ["alice"])
        no_match = self.get("admin", "/admin/users?search=nobody")
        self.assertEqual(no_match.json(), [])
        admins = self.get("admin", "/admin/users?role=admin")
        self.assertEqual([row["username"] for row in admins.json()], ["admin"])
        banned = self.get("admin", "/admin/users?status=banned")
        self.assertEqual(banned.json(), [])
        self.assertEqual(self.get("admin", "/admin/users?limit=1").json()[0]["username"], "alice")

        missing = self.get("admin", "/admin/users/does-not-exist")
        self.assertEqual(missing.status_code, 404, missing.text)

    # -- 2. ban / unban -----------------------------------------------------
    def test_ban_deletes_sessions(self) -> None:
        self.tokens["bob"] = signup(self.client, username="bob")["token"]
        bob_id = user_id(self.db_path, "bob")
        self.assertEqual(
            self.count("SELECT COUNT(*) AS n FROM sessions WHERE user_id = ?", (bob_id,)), 1
        )

        response = self.post(
            "admin",
            f"/admin/users/{self.public_id('bob')}/ban",
            json={"reason": "chargeback fraud"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "banned")
        self.assertEqual(response.json()["sessions_deleted"], 1)
        self.assertEqual(
            self.count("SELECT COUNT(*) AS n FROM sessions WHERE user_id = ?", (bob_id,)), 0
        )
        self.assertEqual(
            fetchone(self.db_path, "SELECT status FROM users WHERE id = ?", (bob_id,))["status"],
            "banned",
        )

        # The old token is dead, and a fresh session still cannot be used.
        self.assertEqual(self.client.get("/me/wallet", headers=self.auth("bob")).status_code, 401)
        relogin = self.client.post(
            "/auth/login", json={"identity": "bob", "password": "test-password-123"}
        )
        self.assertEqual(relogin.status_code, 200, relogin.text)
        self.assertEqual(
            self.client.get(
                "/me/wallet",
                headers={"Authorization": f"Bearer {relogin.json()['token']}"},
            ).status_code,
            403,
        )

        ban_rows = self.audit_rows("action = ?", ("user.ban",))
        self.assertEqual(len(ban_rows), 1)
        self.assertEqual(json.loads(ban_rows[0]["after_json"])["reason"], "chargeback fraud")

        again = self.post(
            "admin", f"/admin/users/{self.public_id('bob')}/ban", json={"reason": "again"}
        )
        self.assertEqual(again.status_code, 409, again.text)

        unban = self.post("admin", f"/admin/users/{self.public_id('bob')}/unban")
        self.assertEqual(unban.status_code, 200, unban.text)
        self.assertEqual(unban.json()["status"], "active")
        self.assertEqual(
            self.count("SELECT COUNT(*) AS n FROM audit_log WHERE action = 'user.unban'"), 1
        )

    def test_cannot_ban_self(self) -> None:
        response = self.post(
            "admin",
            f"/admin/users/{self.public_id('admin')}/ban",
            json={"reason": "testing"},
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(
            fetchone(self.db_path, "SELECT status FROM users WHERE id = ?", (self.admin_id,))[
                "status"
            ],
            "active",
        )
        self.assertEqual(self.count("SELECT COUNT(*) AS n FROM audit_log WHERE action = 'user.ban'"), 0)

    # -- 3. roles -----------------------------------------------------------
    def test_last_admin_cannot_be_demoted(self) -> None:
        admin_public = self.public_id("admin")

        # The key holder has no self-demotion rule, so this exercises the
        # "at least one active admin" invariant itself.
        response = self.client.post(
            f"/admin/users/{admin_public}/role",
            headers={"X-Admin-Key": _ADMIN_KEY},
            json={"role": "customer"},
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("active admin", response.json()["detail"])
        self.assertEqual(
            fetchone(self.db_path, "SELECT role FROM users WHERE id = ?", (self.admin_id,))[
                "role"
            ],
            "admin",
        )

        # An admin session cannot drop its own admin role either.
        response = self.post("admin", f"/admin/users/{admin_public}/role", json={"role": "admin"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            self.post("admin", f"/admin/users/{admin_public}/role", json={"role": "customer"}).status_code,
            400,
        )

        # Two admins: demoting the second is fine, the first still exists.
        self.tokens["bob"] = signup(self.client, username="bob")["token"]
        promote = self.post(
            "admin", f"/admin/users/{self.public_id('bob')}/role", json={"role": "admin"}
        )
        self.assertEqual(promote.status_code, 200, promote.text)
        self.assertEqual(promote.json()["role"], "admin")
        demote = self.post(
            "admin", f"/admin/users/{self.public_id('bob')}/role", json={"role": "customer"}
        )
        self.assertEqual(demote.status_code, 200, demote.text)
        self.assertEqual(demote.json()["role"], "customer")

        role_rows = self.audit_rows("action = ?", ("user.role",))
        self.assertEqual(len(role_rows), 2)  # promote + demote

        bad_role = self.post(
            "admin", f"/admin/users/{self.public_id('bob')}/role", json={"role": "wizard"}
        )
        self.assertEqual(bad_role.status_code, 422, bad_role.text)

    # -- 4. balance adjustments --------------------------------------------
    def test_credit_and_debit_create_audit_rows(self) -> None:
        before = self.balance()
        credit = self.post(
            "admin",
            f"/admin/users/{self.public_id('alice')}/balance",
            json={"amount_cents": 500, "note": "goodwill credit"},
        )
        self.assertEqual(credit.status_code, 200, credit.text)
        self.assertEqual(credit.json()["balance_cents"], before + 500)
        self.assertEqual(credit.json()["kind"], "admin_credit")

        debit = self.post(
            "admin",
            f"/admin/users/{self.public_id('alice')}/balance",
            json={"amount_cents": -200, "note": "manual correction"},
        )
        self.assertEqual(debit.status_code, 200, debit.text)
        self.assertEqual(debit.json()["balance_cents"], before + 300)
        self.assertEqual(debit.json()["kind"], "admin_debit")
        self.assertEqual(self.balance(), before + 300)

        credits = [r for r in self.wallet_rows() if r["kind"] == "admin_credit"]
        self.assertEqual(len(credits), 1)
        self.assertEqual(credits[0]["amount_cents"], 500)
        self.assertEqual(credits[0]["created_by"], self.admin_id)
        self.assertEqual(credits[0]["note"], "goodwill credit")
        debits = [r for r in self.wallet_rows() if r["kind"] == "admin_debit"]
        self.assertEqual(len(debits), 1)
        self.assertEqual(debits[0]["amount_cents"], -200)

        wallet_audits = self.audit_rows("action LIKE ?", ("wallet.admin_%",))
        self.assertEqual(len(wallet_audits), 2)
        self.assertEqual({row["actor_label"] for row in wallet_audits}, {"admin"})
        adjust_audits = self.audit_rows("action = ?", ("user.balance_adjust",))
        self.assertEqual(len(adjust_audits), 2)
        self.assertEqual(json.loads(adjust_audits[0]["after_json"])["note"], "goodwill credit")

        zero = self.post(
            "admin",
            f"/admin/users/{self.public_id('alice')}/balance",
            json={"amount_cents": 0, "note": "nothing"},
        )
        self.assertEqual(zero.status_code, 422, zero.text)
        short_note = self.post(
            "admin",
            f"/admin/users/{self.public_id('alice')}/balance",
            json={"amount_cents": 100, "note": "x"},
        )
        self.assertEqual(short_note.status_code, 422, short_note.text)

    def test_debit_below_zero_is_rejected(self) -> None:
        before = self.balance()
        response = self.post(
            "admin",
            f"/admin/users/{self.public_id('alice')}/balance",
            json={"amount_cents": -(before + 1), "note": "too much"},
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(self.balance(), before)
        self.assertEqual(self.count("SELECT COUNT(*) AS n FROM wallet_transactions WHERE kind = 'admin_debit'"), 0)
        self.assertEqual(self.count("SELECT COUNT(*) AS n FROM audit_log WHERE action = 'user.balance_adjust'"), 0)

        # Exactly the whole balance is allowed.
        allowed = self.post(
            "admin",
            f"/admin/users/{self.public_id('alice')}/balance",
            json={"amount_cents": -before, "note": "full withdrawal"},
        )
        self.assertEqual(allowed.status_code, 200, allowed.text)
        self.assertEqual(allowed.json()["balance_cents"], 0)

    # -- 5. deposits --------------------------------------------------------
    def test_deposit_approve_is_idempotent(self) -> None:
        before = self.balance()
        created = self.post(
            "alice",
            "/me/deposits",
            json={"amount_cents": 500, "method": "bank transfer", "reference": "TX-7"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        deposit_id = created.json()["id"]

        listed = self.get("admin", "/admin/deposits?status=pending")
        self.assertEqual(listed.status_code, 200, listed.text)
        listed_body = listed.json()
        self.assertEqual([row["id"] for row in listed_body["deposits"]], [deposit_id])
        self.assertEqual(listed_body["deposits"][0]["username"], "alice")
        self.assertEqual(listed_body["total"], 1)
        self.assertEqual(listed_body["counts"], {"pending": 1, "approved": 0, "rejected": 0})

        approved = self.post("admin", f"/admin/deposits/{deposit_id}/approve")
        self.assertEqual(approved.status_code, 200, approved.text)
        body = approved.json()
        self.assertEqual(body["status"], "approved")
        self.assertEqual(body["note"], None)
        self.assertEqual(body["decided_by"], "admin")
        self.assertIsNotNone(body["decided_at"])
        self.assertEqual(self.balance(), before + 500)

        again = self.post("admin", f"/admin/deposits/{deposit_id}/approve")
        self.assertEqual(again.status_code, 409, again.text)
        self.assertEqual(self.balance(), before + 500)
        deposit_rows = self.rows(
            "SELECT * FROM wallet_transactions WHERE kind = 'deposit'"
            " AND amount_cents = 500 ORDER BY id"
        )
        self.assertEqual(len(deposit_rows), 1)
        self.assertEqual(deposit_rows[0]["created_by"], self.admin_id)
        self.assertEqual(self.count("SELECT COUNT(*) AS n FROM audit_log WHERE action = 'deposit.approve'"), 1)

        self.assertEqual(
            self.get("admin", "/admin/deposits?status=approved").json()["deposits"][0]["id"],
            deposit_id,
        )
        self.assertEqual(self.get("admin", "/admin/deposits?status=nonsense").status_code, 422)

        # A rejected deposit never touches the balance.
        rejected = self.post(
            "alice", "/me/deposits", json={"amount_cents": 700, "method": "crypto"}
        )
        reject_id = rejected.json()["id"]
        reject = self.post("admin", f"/admin/deposits/{reject_id}/reject", json={"note": "no reference"})
        self.assertEqual(reject.status_code, 200, reject.text)
        self.assertEqual(reject.json()["status"], "rejected")
        self.assertEqual(reject.json()["note"], "no reference")
        self.assertEqual(self.balance(), before + 500)
        self.assertEqual(self.post("admin", f"/admin/deposits/{reject_id}/approve").status_code, 409)
        self.assertEqual(self.post("admin", f"/admin/deposits/{reject_id}/reject", json={"note": "again now"}).status_code, 409)
        self.assertEqual(self.post("admin", "/admin/deposits/999/approve").status_code, 404)
        self.assertEqual(
            self.post("admin", f"/admin/deposits/{reject_id}/reject", json={"note": "x"}).status_code,
            422,
        )

    # -- 6. services --------------------------------------------------------
    def test_service_create_patch_and_bulk(self) -> None:
        listing = self.get("admin", "/admin/services")
        self.assertEqual(listing.status_code, 200, listing.text)
        seeded = {row["code"]: row for row in listing.json()}["ig_followers"]
        for field in (
            "cost_per_1000_cents", "price_per_1000_cents", "margin_pct",
            "margin_bps", "provider_code", "enabled",
        ):
            self.assertIn(field, seeded)

        created = self.post(
            "admin",
            "/admin/services",
            json={
                "code": "test_svc",
                "platform": "instagram",
                "target_kind": "post",
                "action": "like",
                "name": "Test Service",
                "min_quantity": 10,
                "max_quantity": 1000,
                "price_per_1000_cents": 1000,
                "cost_per_1000_cents": 400,
                "provider_code": "manual",
                "tier": "premium",
                "refill_days": 30,
                "tags": "instant,guaranteed",
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        body = created.json()
        self.assertEqual(body["code"], "test_svc")
        self.assertEqual(body["margin_cents"], 600)
        self.assertEqual(body["margin_bps"], 6000)
        self.assertEqual(body["margin_pct"], 60.0)
        self.assertGreater(body["public_id"], 1000)
        self.assertTrue(body["enabled"])

        duplicate = self.post(
            "admin",
            "/admin/services",
            json={
                "code": "test_svc",
                "platform": "instagram",
                "target_kind": "post",
                "action": "like",
                "name": "Again",
            },
        )
        self.assertEqual(duplicate.status_code, 409, duplicate.text)
        bad_provider = self.post(
            "admin",
            "/admin/services",
            json={
                "code": "test_bad",
                "platform": "instagram",
                "target_kind": "post",
                "action": "like",
                "name": "Bad",
                "provider_code": "nope",
            },
        )
        self.assertEqual(bad_provider.status_code, 422, bad_provider.text)

        patched = self.patch(
            "admin",
            "/admin/services/test_svc",
            json={"price_per_1000_cents": 1200, "enabled": False, "tier": "high"},
        )
        self.assertEqual(patched.status_code, 200, patched.text)
        self.assertEqual(patched.json()["price_per_1000_cents"], 1200)
        self.assertFalse(patched.json()["enabled"])
        self.assertEqual(patched.json()["tier"], "high")
        self.assertEqual(patched.json()["min_quantity"], 10)  # untouched

        bad_bounds = self.patch("admin", "/admin/services/test_svc", json={"min_quantity": 5000})
        self.assertEqual(bad_bounds.status_code, 422, bad_bounds.text)
        self.assertEqual(self.patch("admin", "/admin/services/nope", json={"name": "x"}).status_code, 404)
        self.assertEqual(
            self.patch("admin", "/admin/services/test_svc", json={"min_quantity": None}).status_code,
            422,
        )

        # public_id (task 05) is editable, and it stays unique.
        explicit = self.post(
            "admin",
            "/admin/services",
            json={
                "code": "explicit_id_svc",
                "platform": "tiktok",
                "target_kind": "video",
                "action": "view",
                "name": "Explicit id service",
                "public_id": 2000,
            },
        )
        self.assertEqual(explicit.status_code, 201, explicit.text)
        self.assertEqual(explicit.json()["public_id"], 2000)
        moved = self.patch("admin", "/admin/services/explicit_id_svc", json={"public_id": 2001})
        self.assertEqual(moved.status_code, 200, moved.text)
        self.assertEqual(moved.json()["public_id"], 2001)
        taken = seeded["public_id"]
        self.assertEqual(
            self.patch("admin", "/admin/services/explicit_id_svc", json={"public_id": taken}).status_code,
            409,
        )
        self.assertEqual(
            self.post(
                "admin",
                "/admin/services",
                json={
                    "code": "clash_svc",
                    "platform": "tiktok",
                    "target_kind": "video",
                    "action": "view",
                    "name": "Clashing id",
                    "public_id": taken,
                },
            ).status_code,
            409,
        )

        bulk = self.post(
            "admin",
            "/admin/services/bulk",
            json={"codes": ["ig_followers", "ig_likes"], "action": "disable"},
        )
        self.assertEqual(bulk.status_code, 200, bulk.text)
        self.assertEqual(bulk.json()["updated"], 2)
        after_bulk = {row["code"]: row for row in self.get("admin", "/admin/services").json()}
        self.assertFalse(after_bulk["ig_followers"]["enabled"])
        self.assertFalse(after_bulk["ig_likes"]["enabled"])
        self.assertTrue(after_bulk["tt_views"]["enabled"])
        catalogue = {row["code"] for row in self.get("alice", "/services").json()}
        self.assertNotIn("ig_followers", catalogue)

        enable = self.post(
            "admin",
            "/admin/services/bulk",
            json={"codes": ["ig_followers"], "action": "enable"},
        )
        self.assertEqual(enable.status_code, 200, enable.text)
        self.assertTrue(
            {row["code"]: row for row in self.get("admin", "/admin/services").json()}["ig_followers"]["enabled"]
        )

        markup = self.post(
            "admin",
            "/admin/services/bulk",
            json={"codes": ["test_svc"], "action": "set_markup", "markup_bps": 5000},
        )
        self.assertEqual(markup.status_code, 200, markup.text)
        # cost 400 -> 400 * 1.5 = 600 cents per 1000
        self.assertEqual(
            {row["code"]: row for row in self.get("admin", "/admin/services").json()}["test_svc"][
                "price_per_1000_cents"
            ],
            600,
        )
        self.assertEqual(
            self.post("admin", "/admin/services/bulk", json={"codes": ["nope"], "action": "enable"}).status_code,
            404,
        )
        self.assertEqual(
            self.post("admin", "/admin/services/bulk", json={"codes": ["ig_likes"], "action": "set_markup"}).status_code,
            422,
        )

        bulk_rows = self.audit_rows("action LIKE ?", ("service.bulk_%",))
        self.assertEqual(len(bulk_rows), 4)  # disable x2, enable x1, set_markup x1

    def test_categories_and_price_rules(self) -> None:
        created = self.post(
            "admin",
            "/admin/categories",
            json={"platform": "instagram", "name": "Instagram Followers", "sort_order": 2},
        )
        self.assertEqual(created.status_code, 201, created.text)
        category = created.json()
        self.assertEqual(category["platform"], "instagram")
        self.assertTrue(category["enabled"])
        self.assertEqual(category["service_count"], 0)

        duplicate = self.post(
            "admin",
            "/admin/categories",
            json={"platform": "instagram", "name": "Instagram Followers"},
        )
        self.assertEqual(duplicate.status_code, 409, duplicate.text)

        patched = self.patch(
            "admin", f"/admin/categories/{category['id']}", json={"name": "IG Followers", "enabled": False}
        )
        self.assertEqual(patched.status_code, 200, patched.text)
        self.assertEqual(patched.json()["name"], "IG Followers")
        self.assertFalse(patched.json()["enabled"])
        self.assertEqual(
            self.patch("admin", "/admin/categories/999", json={"name": "x"}).status_code, 404
        )
        self.assertEqual(
            [row["name"] for row in self.get("admin", "/admin/categories").json()],
            ["IG Followers"],
        )

        rule = self.post(
            "admin",
            "/admin/price-rules",
            json={"service_code": "ig_followers", "role": "reseller", "discount_bps": 500},
        )
        self.assertEqual(rule.status_code, 201, rule.text)
        rule_body = rule.json()
        self.assertEqual(rule_body["discount_bps"], 500)
        self.assertEqual(rule_body["role"], "reseller")
        self.assertTrue(rule_body["enabled"])

        updated = self.patch(
            "admin", f"/admin/price-rules/{rule_body['id']}", json={"enabled": False}
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertFalse(updated.json()["enabled"])
        self.assertEqual(updated.json()["discount_bps"], 500)

        edited = self.patch(
            "admin", f"/admin/price-rules/{rule_body['id']}", json={"discount_bps": 1500}
        )
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(edited.json()["discount_bps"], 1500)

        self.assertEqual(
            self.post("admin", "/admin/price-rules", json={"discount_bps": 9001}).status_code, 422
        )
        self.assertEqual(
            self.post("admin", "/admin/price-rules", json={"service_code": "nope", "discount_bps": 100}).status_code,
            422,
        )
        self.assertEqual(
            self.get("admin", "/admin/price-rules").json()[0]["id"], rule_body["id"]
        )
        self.assertEqual(
            self.patch("admin", "/admin/price-rules/999", json={"enabled": True}).status_code, 404
        )
        self.assertEqual(self.count("SELECT COUNT(*) AS n FROM audit_log WHERE action LIKE 'price_rule.%'"), 3)

    # -- 8. orders ----------------------------------------------------------
    def test_admin_order_filters_and_actions(self) -> None:
        first = self.create_order()
        self.assertEqual(first.status_code, 202, first.text)
        first_id = first.json()["id"]
        second = self.create_order(quantity=1000)
        second_id = second.json()["id"]

        listing = self.get("admin", "/admin/orders")
        self.assertEqual(listing.status_code, 200, listing.text)
        listing_body = listing.json()
        self.assertEqual(listing_body["total"], 2)
        self.assertEqual(len(listing_body["orders"]), 2)
        row = listing_body["orders"][0]
        self.assertEqual(row["username"], "alice")
        self.assertEqual(row["public_id"], second_id)

        self.assertEqual(
            self.get("admin", "/admin/orders?user=alice").json()["orders"][0]["public_id"], second_id
        )
        nobody = self.get("admin", "/admin/orders?user=nobody").json()
        self.assertEqual(nobody["orders"], [])
        self.assertEqual(nobody["total"], 0)
        self.assertEqual(
            [r["public_id"] for r in self.get("admin", "/admin/orders?service=ig_followers").json()["orders"]],
            [second_id, first_id],
        )
        self.assertEqual(
            [r["public_id"] for r in self.get("admin", f"/admin/orders?search={first_id}").json()["orders"]],
            [first_id],
        )
        self.assertEqual(
            [r["public_id"] for r in self.get("admin", "/admin/orders?from=2000-01-01").json()["orders"]],
            [second_id, first_id],
        )
        self.assertEqual(self.get("admin", "/admin/orders?to=2000-01-01").json()["orders"], [])
        self.assertEqual(self.get("admin", "/admin/orders?status=pending").json()["orders"][0]["public_id"], second_id)
        self.assertEqual(self.get("admin", "/admin/orders?status=nonsense").status_code, 422)
        self.assertEqual(
            self.get("admin", "/admin/orders?limit=1").json()["orders"][0]["public_id"], second_id
        )
        self.assertEqual(
            self.get("admin", "/admin/orders?limit=1&offset=1").json()["orders"][0]["public_id"], first_id
        )

        before = self.balance()
        cancelled = self.post("admin", f"/admin/orders/{first_id}/cancel")
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        self.assertEqual(cancelled.json()["status"], "cancelled")
        self.assertEqual(cancelled.json()["refunded_cents"], _ORDER_COST)
        self.assertEqual(self.balance(), before + _ORDER_COST)
        self.assertEqual(self.post("admin", f"/admin/orders/{first_id}/cancel").status_code, 409)
        self.assertEqual(self.post("admin", "/admin/orders/unknown/cancel").status_code, 404)

        completed = self.post("admin", f"/admin/orders/{second_id}/complete")
        self.assertEqual(completed.status_code, 200, completed.text)
        self.assertEqual(completed.json()["status"], "completed")
        self.assertEqual(self.post("admin", f"/admin/orders/{second_id}/complete").status_code, 409)

        status_rows = self.audit_rows("action = ?", ("order.status",))
        self.assertGreaterEqual(len(status_rows), 2)

    def test_admin_partial_refunds_correctly(self) -> None:
        created = self.create_order()
        public_id = created.json()["id"]
        self.assertEqual(created.json()["charge_cents"], _ORDER_COST)
        before = self.balance()

        too_many = self.post(
            "admin", f"/admin/orders/{public_id}/partial", json={"delivered_quantity": 251}
        )
        self.assertEqual(too_many.status_code, 422, too_many.text)

        partial = self.post(
            "admin", f"/admin/orders/{public_id}/partial", json={"delivered_quantity": 100}
        )
        self.assertEqual(partial.status_code, 200, partial.text)
        body = partial.json()
        self.assertEqual(body["status"], "partial")
        self.assertEqual(body["delivered_quantity"], 100)
        # 100/250 delivered -> ceil(30 * 100 / 250) = 12 cents earned, 18 refunded.
        self.assertEqual(body["refunded_cents"], 18)
        self.assertEqual(self.balance(), before + 18)

        refunds = [r for r in self.wallet_rows() if r["kind"] == "refund"]
        self.assertEqual(len(refunds), 1)
        self.assertEqual(refunds[0]["amount_cents"], 18)
        self.assertEqual(
            self.count("SELECT COUNT(*) AS n FROM audit_log WHERE action = 'orders.unknown'"), 0
        )

    def test_resend_is_refused_for_a_refunded_order(self) -> None:
        created = self.create_order()
        public_id = created.json()["id"]
        execute(
            self.db_path,
            "UPDATE orders SET status = 'failed', refunded_cents = charge_cents WHERE public_id = ?",
            (public_id,),
        )
        response = self.post("admin", f"/admin/orders/{public_id}/resend")
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("refunded", response.json()["detail"])
        self.assertEqual(
            fetchone(self.db_path, "SELECT status FROM orders WHERE public_id = ?", (public_id,))[
                "status"
            ],
            "failed",
        )

        # An unrefunded dead-letter order may be resent and goes back to pending.
        other = self.create_order()
        other_id = other.json()["id"]
        execute(
            self.db_path,
            "UPDATE orders SET status = 'dead_letter', refunded_cents = 0 WHERE public_id = ?",
            (other_id,),
        )
        resent = self.post("admin", f"/admin/orders/{other_id}/resend")
        self.assertEqual(resent.status_code, 200, resent.text)
        self.assertEqual(resent.json()["status"], "pending")
        self.assertEqual(resent.json()["attempts"], 0)
        self.assertIsNone(resent.json()["last_error"])
        self.assertEqual(self.post("admin", f"/admin/orders/{other_id}/resend").status_code, 409)
        self.assertEqual(self.post("admin", "/admin/orders/missing/resend").status_code, 404)

    # -- 9. refills ---------------------------------------------------------
    def test_refill_requests_are_decided_by_admin(self) -> None:
        self.patch("admin", "/admin/services/ig_followers", json={"refill_days": 30})
        created = self.create_order()
        public_id = created.json()["id"]
        self.post("admin", f"/admin/orders/{public_id}/complete")

        refill = self.post("alice", f"/me/orders/{public_id}/refill")
        self.assertEqual(refill.status_code, 201, refill.text)
        refill_id = refill.json()["id"]

        pending = self.get("admin", "/admin/refills?status=pending")
        self.assertEqual(pending.status_code, 200, pending.text)
        self.assertEqual(pending.json()[0]["id"], refill_id)
        self.assertEqual(pending.json()[0]["order_public_id"], public_id)
        self.assertEqual(pending.json()[0]["username"], "alice")

        done = self.post("admin", f"/admin/refills/{refill_id}/done")
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(done.json()["status"], "done")
        self.assertIsNotNone(done.json()["decided_at"])
        self.assertEqual(self.post("admin", f"/admin/refills/{refill_id}/done").status_code, 409)

        second_order = self.create_order()
        second_id = second_order.json()["id"]
        self.post("admin", f"/admin/orders/{second_id}/complete")
        second_refill = self.post("alice", f"/me/orders/{second_id}/refill").json()
        rejected = self.post(
            "admin", f"/admin/refills/{second_refill['id']}/reject", json={"note": "outside window"}
        )
        self.assertEqual(rejected.status_code, 200, rejected.text)
        self.assertEqual(rejected.json()["status"], "rejected")
        self.assertEqual(rejected.json()["note"], "outside window")
        self.assertEqual(self.post("admin", "/admin/refills/999/done").status_code, 404)
        self.assertEqual(
            self.post("admin", f"/admin/refills/{second_refill['id']}/reject", json={"note": "x"}).status_code,
            422,
        )
        self.assertEqual(
            self.count("SELECT COUNT(*) AS n FROM audit_log WHERE action LIKE 'refill.%'"), 2
        )
        self.assertEqual(self.get("admin", "/admin/refills?status=nonsense").status_code, 422)

    # -- 4. balance via the legacy key -------------------------------------
    def test_admin_key_balance_adjustment_has_no_session_actor(self) -> None:
        before = self.balance()
        response = self.client.post(
            f"/admin/users/{self.public_id('alice')}/balance",
            headers={"X-Admin-Key": _ADMIN_KEY},
            json={"amount_cents": 100, "note": "key holder credit"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.balance(), before + 100)
        row = self.wallet_rows()[-1]
        self.assertIsNone(row["created_by"])
        audit = self.audit_rows("action = ?", ("user.balance_adjust",))
        self.assertEqual(audit[0]["actor_label"], "admin-key")
        self.assertIsNone(audit[0]["actor_user_id"])


if __name__ == "__main__":
    unittest.main()
