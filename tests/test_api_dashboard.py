"""API dashboard (``/api-section``): key usage, docs and the connection test."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import create_app
from app.apikeys.dashboard import ACTION_DOCS
from app.apikeys.reseller import ACTION_HANDLERS
from app.config import Settings
from tests.support import execute, fetchone, fund, signup, user_id

_TARGET = "https://www.instagram.com/some.user/"
#: ig_followers: 120 cents per 1000 -> 250 units cost 30 cents.
_UNIT_COST = 30


class ApiDashboardTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.db_path = self.tmp_path / "panel.db"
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
        for who in ("alice", "bob"):
            self.tokens[who] = signup(self.client, username=who)["token"]
        fund(self.db_path, "alice", 1_000_000)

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

    def rows(self, statement: str, params: tuple = ()):
        connection = sqlite3.connect(str(self.db_path))
        connection.row_factory = sqlite3.Row
        try:
            return connection.execute(statement, params).fetchall()
        finally:
            connection.close()

    def generate(self, who: str = "alice", name: str = "dashboard") -> dict:
        response = self.post(who, "/api-section/keys/generate", json={"name": name})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def keys(self, who: str = "alice") -> list[dict]:
        response = self.get(who, "/api-section/keys")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def service_public_id(self, code: str = "ig_followers") -> int:
        row = fetchone(
            self.db_path, "SELECT public_id FROM services WHERE code = ?", (code,)
        )
        assert row is not None
        return int(row["public_id"])

    def reseller(self, key: str, **fields):
        return self.client.post("/api/v2", data={"key": key, **fields})

    def reseller_order(self, key: str, quantity: int = 250) -> str:
        response = self.reseller(
            key,
            action="add",
            service=self.service_public_id(),
            link=_TARGET,
            quantity=quantity,
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertIn("order", body, body)
        return body["order"]

    def website_order(self, who: str = "alice", quantity: int = 250):
        response = self.post(
            who,
            "/orders",
            json={
                "service_code": "ig_followers",
                "target": _TARGET,
                "quantity": quantity,
            },
        )
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()

    # -- 1/3. generation ---------------------------------------------------
    def test_generate_returns_the_key_once_and_stores_only_the_hash(self) -> None:
        created = self.generate(name="dashboard key")
        raw_key = created["key"]
        self.assertTrue(raw_key.startswith("smm_"))
        self.assertEqual(created["prefix"], raw_key[:8])
        self.assertEqual(created["name"], "dashboard key")
        self.assertEqual(created["status"], "active")
        self.assertEqual(created["orders_count"], 0)
        self.assertEqual(created["spend_cents"], 0)
        self.assertIsNone(created["last_used_at"])
        self.assertEqual(
            created["created_at"],
            self.rows("SELECT created_at FROM api_keys")[0]["created_at"],
        )

        stored = self.rows("SELECT * FROM api_keys")[0]
        self.assertEqual(stored["key_hash"], hashlib.sha256(raw_key.encode()).hexdigest())
        self.assertNotIn(raw_key, json.dumps(dict(stored)))
        self.assertEqual(stored["user_id"], user_id(self.db_path, "alice"))

        listing = self.keys()
        self.assertEqual(len(listing), 1)
        self.assertNotIn("key", listing[0])
        self.assertNotIn(raw_key, json.dumps(listing))
        self.assertEqual(listing[0]["prefix"], created["prefix"])

        audit = self.rows("SELECT * FROM audit_log WHERE action = 'api_key.create'")
        self.assertEqual(len(audit), 1)
        self.assertIn(created["prefix"], audit[0]["after_json"])
        self.assertNotIn(raw_key, audit[0]["after_json"])

        # Same five-active-key ceiling as POST /me/api-keys.
        for index in range(4):
            self.generate(name=f"extra-{index}")
        self.assertEqual(len(self.keys()), 5)
        sixth = self.post(
            "alice", "/api-section/keys/generate", json={"name": "one-too-many"}
        )
        self.assertEqual(sixth.status_code, 429, sixth.text)

        # Errors of the section as a whole.
        self.client.cookies.clear()
        self.assertEqual(
            self.client.post("/api-section/keys/generate", json={"name": "x"}).status_code,
            401,
        )
        self.assertEqual(
            self.client.get("/api-section/keys").status_code, 401
        )
        self.assertEqual(
            self.post("alice", "/api-section/keys/generate", json={}).status_code, 422
        )
        self.assertEqual(
            self.get("alice", "/api-section/docs/no-such-route").status_code, 404
        )

    # -- 2. usage counters -------------------------------------------------
    def test_usage_counters_only_count_orders_placed_with_that_key(self) -> None:
        first = self.generate(name="first")
        second = self.generate(name="second")

        first_order = self.reseller_order(first["key"], quantity=250)
        self.reseller_order(second["key"], quantity=500)
        website = self.website_order(quantity=250)

        api_key_ids = {
            row["public_id"]: row["api_key_id"]
            for row in self.rows("SELECT public_id, api_key_id FROM orders")
        }
        self.assertEqual(api_key_ids[first_order], first["id"])
        self.assertIsNone(api_key_ids[website["id"]])

        by_name = {item["name"]: item for item in self.keys()}
        self.assertEqual(by_name["first"]["orders_count"], 1)
        self.assertEqual(by_name["first"]["spend_cents"], _UNIT_COST)
        self.assertEqual(by_name["second"]["orders_count"], 1)
        self.assertEqual(by_name["second"]["spend_cents"], 2 * _UNIT_COST)

        # A refund reduces the spend but not the order count.
        execute(
            self.db_path,
            "UPDATE orders SET refunded_cents = 10 WHERE public_id = ?",
            (first_order,),
        )
        by_name = {item["name"]: item for item in self.keys()}
        self.assertEqual(by_name["first"]["orders_count"], 1)
        self.assertEqual(by_name["first"]["spend_cents"], _UNIT_COST - 10)

        # The API key is remembered as used by the reseller API.
        used = self.rows("SELECT * FROM api_keys WHERE id = ?", (first["id"],))[0]
        self.assertIsNotNone(used["last_used_at"])

        # Website orders are never counted for a key.
        self.assertEqual(
            sum(item["orders_count"] for item in self.keys()), 2
        )
        self.assertEqual(
            self.rows("SELECT * FROM orders WHERE api_key_id IS NULL")[0]["public_id"],
            website["id"],
        )

    # -- 3/4. ownership and revocation -------------------------------------
    def test_a_user_cannot_list_or_revoke_another_users_key(self) -> None:
        created = self.generate()
        self.assertEqual(self.keys("bob"), [])

        foreign_revoke = self.post(
            "bob", f"/api-section/keys/{created['id']}/revoke"
        )
        self.assertEqual(foreign_revoke.status_code, 404, foreign_revoke.text)
        self.assertEqual(self.keys()[0]["status"], "active")

        unknown = self.post("alice", "/api-section/keys/9999/revoke")
        self.assertEqual(unknown.status_code, 404)
        bad_id = self.post("alice", "/api-section/keys/not-an-int/revoke")
        self.assertEqual(bad_id.status_code, 422)

    def test_revoke_flips_the_status_and_returns_the_key_list(self) -> None:
        created = self.generate(name="to-revoke")
        self.assertEqual(self.reseller(created["key"], action="balance").status_code, 200)

        response = self.post("alice", f"/api-section/keys/{created['id']}/revoke")
        self.assertEqual(response.status_code, 200, response.text)
        listed = response.json()
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["id"], created["id"])
        self.assertEqual(listed[0]["status"], "revoked")
        self.assertNotIn("key", listed[0])
        self.assertEqual(
            self.rows("SELECT revoked_at FROM api_keys")[0]["revoked_at"] is not None,
            True,
        )
        self.assertEqual(
            len(self.rows("SELECT * FROM audit_log WHERE action = 'api_key.revoke'")),
            1,
        )

        # The revoked key stops working through the reseller API.
        rejected = self.reseller(created["key"], action="balance")
        self.assertEqual(rejected.status_code, 200)
        self.assertEqual(rejected.json(), {"error": "invalid or revoked API key"})

        again = self.post("alice", f"/api-section/keys/{created['id']}/revoke")
        self.assertEqual(again.status_code, 409)

    # -- 5. documentation --------------------------------------------------
    def test_docs_cover_exactly_the_actions_the_reseller_api_handles(self) -> None:
        response = self.get("alice", "/api-section/docs")
        self.assertEqual(response.status_code, 200, response.text)
        docs = response.json()

        documented = {entry["action"] for entry in docs["actions"]}
        self.assertEqual(documented, set(ACTION_HANDLERS))
        self.assertEqual(set(ACTION_DOCS), set(ACTION_HANDLERS))
        self.assertEqual(docs["method"], "POST")
        self.assertTrue(docs["url"].endswith("/api/v2"), docs["url"])
        self.assertEqual(docs["currency"], "USD")
        self.assertIn("application/json", docs["content_types"])

        for entry in docs["actions"]:
            with self.subTest(action=entry["action"]):
                self.assertTrue(entry["description"])
                names = {parameter["name"] for parameter in entry["parameters"]}
                self.assertIn("key", names)
                self.assertIn("action", names)
                self.assertEqual(entry["example_request"]["action"], entry["action"])
                self.assertEqual(entry["example_request"]["key"], "smm_example_key")
                self.assertTrue(entry["example_response"])

        by_action = {entry["action"]: entry for entry in docs["actions"]}
        add_parameters = {item["name"] for item in by_action["add"]["parameters"]}
        self.assertTrue({"service", "link", "quantity"} <= add_parameters)
        self.assertIn("balance", by_action["balance"]["example_response"])
        self.assertIn("order", by_action["add"]["example_response"])

        self.client.cookies.clear()
        self.assertEqual(self.client.get("/api-section/docs").status_code, 401)

    # -- 6. connection test ------------------------------------------------
    def test_connection_test_reports_valid_revoked_and_foreign_keys(self) -> None:
        created = self.generate()
        raw_key = created["key"]

        ok = self.post("alice", "/api-section/test", json={"key": raw_key})
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertEqual(
            ok.json(),
            {
                "ok": True,
                "balance": "10000.00",
                "currency": "USD",
                "key_prefix": created["prefix"],
            },
        )
        self.assertNotIn(raw_key, ok.text)

        revoked = self.post("alice", f"/api-section/keys/{created['id']}/revoke")
        self.assertEqual(revoked.status_code, 200)
        revoked_test = self.post("alice", "/api-section/test", json={"key": raw_key})
        self.assertEqual(revoked_test.status_code, 200)
        self.assertFalse(revoked_test.json()["ok"])
        self.assertIn("revoked", revoked_test.json()["error"])

        bob_key = self.generate(who="bob", name="bob key")["key"]
        foreign = self.post("alice", "/api-section/test", json={"key": bob_key})
        self.assertEqual(foreign.status_code, 200)
        self.assertFalse(foreign.json()["ok"])
        self.assertIn("another account", foreign.json()["error"])
        self.assertNotIn(bob_key, foreign.text)

        unknown = self.post("alice", "/api-section/test", json={"key": "smm_not_a_key"})
        self.assertEqual(unknown.status_code, 200)
        self.assertEqual(unknown.json(), {"ok": False, "error": "invalid API key"})

        self.assertEqual(
            self.post("alice", "/api-section/test", json={"key": "short"}).status_code,
            422,
        )

    # -- 7. rate limits ----------------------------------------------------
    def rate_limited_app(self, **overrides) -> TestClient:
        settings = Settings(
            database_path=self.tmp_path / f"limits-{len(overrides)}-{id(overrides)}.db",
            embed_worker=False,
            run_scheduler=False,
            allow_url_expansion=False,
            log_level="WARNING",
            **overrides,
        )
        client = TestClient(create_app(settings))
        client.__enter__()
        return client

    def test_section_is_rate_limited_per_user(self) -> None:
        client = self.rate_limited_app(rate_public_per_min=3)
        try:
            token = signup(client, username="carol")["token"]
            headers = {"Authorization": f"Bearer {token}"}
            for _ in range(3):
                response = client.get("/api-section/keys", headers=headers)
                self.assertEqual(response.status_code, 200, response.text)
            blocked = client.get("/api-section/keys", headers=headers)
            self.assertEqual(blocked.status_code, 429, blocked.text)
            self.assertIn("Retry-After", blocked.headers)
        finally:
            client.__exit__(None, None, None)

    def test_connection_test_spends_the_keys_own_api_quota(self) -> None:
        client = self.rate_limited_app(rate_public_per_min=60, rate_api_per_min=2)
        try:
            token = signup(client, username="dave")["token"]
            headers = {"Authorization": f"Bearer {token}"}
            created = client.post(
                "/api-section/keys/generate", headers=headers, json={"name": "quota"}
            ).json()
            for _ in range(2):
                response = client.post(
                    "/api-section/test", headers=headers, json={"key": created["key"]}
                )
                self.assertEqual(response.status_code, 200, response.text)
                self.assertTrue(response.json()["ok"])
            blocked = client.post(
                "/api-section/test", headers=headers, json={"key": created["key"]}
            )
            self.assertEqual(blocked.status_code, 429, blocked.text)
            # The same bucket is what POST /api/v2 spends.
            reseller = client.post(
                "/api/v2", data={"key": created["key"], "action": "balance"}
            )
            self.assertEqual(reseller.status_code, 429, reseller.text)
        finally:
            client.__exit__(None, None, None)


if __name__ == "__main__":
    unittest.main()
