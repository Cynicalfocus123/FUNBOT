"""Reseller API (``/api/v2``), API key management and rate limiting."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fastapi import Request
from fastapi.testclient import TestClient

from app.api import create_app
from app.config import Settings
from app.ratelimit import client_ip
from tests.support import fetchone, fund, signup, signup_admin, user_id

_TARGET = "https://www.instagram.com/some.user/"
_ORDER_COST = 30  # ig_followers: 120 cents / 1000 * 250 units


class ApiKeyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.db_path = self.tmp_path / "panel.db"
        self.settings = Settings(
            database_path=self.db_path,
            embed_worker=False,
            allow_url_expansion=False,
            log_level="WARNING",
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
        self.tokens["bob"] = signup(self.client, username="bob")["token"]
        fund(self.db_path, "alice", 1_000_000)
        self.alice_id = user_id(self.db_path, "alice")
        self.bob_id = user_id(self.db_path, "bob")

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

    def balance(self, username: str = "alice") -> int:
        row = fetchone(
            self.db_path, "SELECT balance_cents FROM users WHERE username = ?", (username,)
        )
        assert row is not None
        return int(row["balance_cents"])

    def create_key(self, who: str = "alice", name: str = "reseller") -> dict:
        response = self.post(who, "/me/api-keys", json={"name": name})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def api(self, **fields):
        """Call the reseller API the way panel software does: form encoded."""
        return self.client.post("/api/v2", data=fields)

    def service_public_id(self, code: str = "ig_followers") -> int:
        row = fetchone(
            self.db_path, "SELECT public_id FROM services WHERE code = ?", (code,)
        )
        return int(row["public_id"])

    def rl_app(self, **overrides) -> tuple[TestClient, Settings]:
        """A dedicated app instance, for tests that need tiny rate limits."""
        settings = Settings(
            database_path=self.tmp_path / f"app-{len(overrides)}-{id(overrides)}.db",
            embed_worker=False,
            allow_url_expansion=False,
            log_level="WARNING",
            **overrides,
        )
        client = TestClient(create_app(settings))
        client.__enter__()
        return client, settings

    # -- 2. key management -------------------------------------------------
    def test_key_is_shown_once_and_only_its_hash_is_stored(self) -> None:
        created = self.create_key()
        raw_key = created["key"]
        self.assertTrue(raw_key.startswith("smm_"))
        self.assertGreater(len(raw_key), 40)
        self.assertEqual(created["prefix"], raw_key[:8])
        self.assertEqual(created["name"], "reseller")
        self.assertTrue(created["active"])
        self.assertIsNone(created["revoked_at"])
        self.assertIsNone(created["last_used_at"])
        self.assertNotIn("key_hash", created)

        row = self.rows("SELECT * FROM api_keys ORDER BY id")[0]
        self.assertEqual(row["key_hash"], hashlib.sha256(raw_key.encode()).hexdigest())
        self.assertEqual(row["prefix"], raw_key[:8])
        self.assertEqual(row["user_id"], self.alice_id)
        self.assertNotIn(raw_key, json.dumps(dict(row)))
        self.assertNotEqual(row["key_hash"], raw_key)

        # Afterwards only the prefix is ever visible.
        listing = self.get("alice", "/me/api-keys")
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertEqual(len(listing.json()), 1)
        entry = listing.json()[0]
        self.assertNotIn("key", entry)
        self.assertEqual(entry["prefix"], created["prefix"])
        self.assertNotIn(raw_key, listing.text)
        self.assertEqual(self.get("bob", "/me/api-keys").json(), [])

        # The audit trail records the key's identity, never the secret.
        audit = self.rows("SELECT * FROM audit_log WHERE action = 'api_key.create'")
        self.assertEqual(len(audit), 1)
        self.assertEqual(audit[0]["actor_label"], "alice")
        self.assertIn(created["prefix"], audit[0]["after_json"])
        self.assertNotIn(raw_key, audit[0]["after_json"])

        # Using the key records last_used_at.
        first_call = self.api(key=raw_key, action="balance")
        self.assertEqual(first_call.status_code, 200, first_call.text)
        used = self.rows("SELECT * FROM api_keys")[0]
        self.assertIsNotNone(used["last_used_at"])

        # At most five active keys.
        for index in range(4):
            self.create_key(name=f"extra-{index}")
        self.assertEqual(len(self.get("alice", "/me/api-keys").json()), 5)
        sixth = self.post("alice", "/me/api-keys", json={"name": "one-too-many"})
        self.assertEqual(sixth.status_code, 429, sixth.text)
        self.assertIn("5", sixth.json()["detail"])

        # Revoking frees a slot, and revocation is audited.
        revoked = self.post(
            "alice", f"/me/api-keys/{listing.json()[0]['id']}/revoke"
        )
        self.assertEqual(revoked.status_code, 200, revoked.text)
        self.assertIsNotNone(revoked.json()["revoked_at"])
        self.assertFalse(revoked.json()["active"])
        self.assertEqual(
            len(self.rows("SELECT * FROM audit_log WHERE action = 'api_key.revoke'")), 1
        )
        self.assertEqual(
            self.post("alice", "/me/api-keys", json={"name": "replacement"}).status_code,
            201,
        )

        # Keys belong to their owner.
        self.assertEqual(
            self.post(
                "bob", f"/me/api-keys/{listing.json()[0]['id']}/revoke"
            ).status_code,
            404,
        )
        self.assertEqual(
            self.post("alice", "/me/api-keys/9999/revoke").status_code, 404
        )
        self.assertEqual(
            self.post("alice", "/me/api-keys/not-an-int/revoke").status_code, 422
        )
        self.assertEqual(
            self.post("alice", "/me/api-keys", json={"name": ""}).status_code, 422
        )

    def test_revoked_key_is_rejected_and_cannot_be_revoked_twice(self) -> None:
        created = self.create_key()
        raw_key = created["key"]
        allowed = self.api(key=raw_key, action="balance")
        self.assertEqual(allowed.status_code, 200, allowed.text)
        self.assertEqual(allowed.json(), {"balance": "10000.00", "currency": "USD"})

        again = self.post("alice", f"/me/api-keys/{created['id']}/revoke")
        self.assertEqual(again.status_code, 200, again.text)
        rejected = self.api(key=raw_key, action="balance")
        self.assertEqual(rejected.status_code, 200)
        self.assertEqual(rejected.json(), {"error": "invalid or revoked API key"})
        self.assertNotIn("balance", rejected.json())

        self.assertEqual(
            self.post("alice", f"/me/api-keys/{created['id']}/revoke").status_code, 409
        )

    def test_key_owner_cannot_read_other_users_orders(self) -> None:
        key = self.create_key()["key"]
        # Bob owns an order; Alice's key must not be able to see it.
        fund(self.db_path, "bob", 10_000)
        bob_order = self.post(
            "bob",
            "/orders",
            json={
                "service_code": "ig_followers",
                "target": _TARGET,
                "quantity": 250,
            },
        )
        self.assertEqual(bob_order.status_code, 202, bob_order.text)
        bob_public = bob_order.json()["id"]

        single = self.api(key=key, action="status", order=bob_public)
        self.assertEqual(single.status_code, 200)
        self.assertEqual(single.json(), {"error": "order not found"})

        batch = self.api(key=key, action="status", orders=bob_public)
        self.assertEqual(batch.json(), {bob_public: {"error": "order not found"}})

    # -- 3. reseller API ---------------------------------------------------
    def test_services_action(self) -> None:
        key = self.create_key()["key"]
        response = self.api(key=key, action="services")
        self.assertEqual(response.status_code, 200, response.text)
        catalogue = {item["service"]: item for item in response.json()}
        public_id = self.service_public_id()
        self.assertIn(public_id, catalogue)
        entry = catalogue[public_id]
        self.assertEqual(entry["name"], "Instagram Followers")
        self.assertEqual(entry["type"], "Default")
        self.assertEqual(entry["rate"], "1.20")  # 120 cents per 1000
        self.assertEqual(entry["min"], 100)
        self.assertEqual(entry["max"], 100_000)
        self.assertEqual(entry["refill"], False)
        self.assertEqual(entry["cancel"], True)
        self.assertEqual(entry["dripfeed"], False)
        self.assertIn("category", entry)

        # The rate follows the key owner's role pricing.
        rule = self.post(
            "admin",
            "/admin/price-rules",
            json={"service_code": "ig_followers", "role": "reseller", "discount_bps": 1000},
        )
        self.assertEqual(rule.status_code, 201, rule.text)
        promoted = self.post(
            "admin",
            f"/admin/users/{self._public_id('alice')}/role",
            json={"role": "reseller"},
        )
        self.assertEqual(promoted.status_code, 200, promoted.text)
        reseller = {
            item["service"]: item
            for item in self.api(key=key, action="services").json()
        }[public_id]
        self.assertEqual(reseller["rate"], "1.08")

    def _public_id(self, username: str) -> str:
        row = fetchone(
            self.db_path, "SELECT public_id FROM users WHERE username = ?", (username,)
        )
        assert row is not None
        return row["public_id"]

    def test_add_charges_the_wallet_like_post_orders(self) -> None:
        key = self.create_key()["key"]
        public_id = self.service_public_id()
        before = self.balance()

        added = self.api(
            key=key, action="add", service=public_id, link=_TARGET, quantity=250
        )
        self.assertEqual(added.status_code, 200, added.text)
        order_public = added.json()["order"]
        self.assertEqual(self.balance(), before - _ORDER_COST)

        order = self.rows(
            "SELECT * FROM orders WHERE public_id = ?", (order_public,)
        )[0]
        self.assertEqual(order["user_id"], self.alice_id)
        self.assertEqual(order["service_code"], "ig_followers")
        self.assertEqual(order["charge_cents"], _ORDER_COST)
        self.assertEqual(order["status"], "pending")

        journal = self.rows(
            "SELECT * FROM wallet_transactions WHERE order_id = ?", (order["id"],)
        )
        self.assertEqual(len(journal), 1)
        self.assertEqual(journal[0]["kind"], "order_charge")
        self.assertEqual(journal[0]["amount_cents"], -_ORDER_COST)

        # The same service and quantity through POST /orders costs the same.
        rest = self.post(
            "alice",
            "/orders",
            json={
                "service_code": "ig_followers",
                "target": _TARGET,
                "quantity": 250,
            },
        )
        self.assertEqual(rest.status_code, 202, rest.text)
        self.assertEqual(rest.json()["charge_cents"], order["charge_cents"])

        # JSON bodies work too.
        as_json = self.client.post(
            "/api/v2",
            json={
                "key": key,
                "action": "add",
                "service": public_id,
                "link": _TARGET,
                "quantity": 100,
            },
        )
        self.assertEqual(as_json.status_code, 200, as_json.text)
        self.assertIn("order", as_json.json())

        # Failures are HTTP 200 with an error, never exceptions.
        no_funds = self.api(
            key=self.create_key("bob", "bobs-key")["key"],
            action="add",
            service=public_id,
            link=_TARGET,
            quantity=250,
        )
        self.assertEqual(no_funds.status_code, 200)
        self.assertIn("insufficient balance", no_funds.json()["error"])

        self.assertIn(
            "incorrect service id",
            self.api(key=key, action="add", service=999_999, link=_TARGET, quantity=250)
            .json()["error"],
        )
        self.assertIn(
            "link is required",
            self.api(key=key, action="add", service=public_id, quantity=250).json()[
                "error"
            ],
        )
        self.assertIn(
            "quantity",
            self.api(
                key=key, action="add", service=public_id, link=_TARGET, quantity=1
            ).json()["error"],
        )
        self.assertIn(
            "runs and interval",
            self.api(
                key=key,
                action="add",
                service=public_id,
                link=_TARGET,
                quantity=250,
                runs=2,
            ).json()["error"],
        )

    def test_status_single_and_batch(self) -> None:
        key = self.create_key()["key"]
        public_id = self.service_public_id()
        first = self.api(
            key=key, action="add", service=public_id, link=_TARGET, quantity=250
        ).json()["order"]
        second = self.api(
            key=key, action="add", service=public_id, link=_TARGET, quantity=100
        ).json()["order"]

        single = self.api(key=key, action="status", order=first)
        self.assertEqual(single.status_code, 200, single.text)
        self.assertEqual(
            single.json(),
            {
                "charge": "0.30",
                "start_count": 0,
                "status": "Pending",
                "remains": 250,
                "currency": "USD",
            },
        )

        batch = self.api(key=key, action="status", orders=f"{first},{second}")
        self.assertEqual(batch.status_code, 200, batch.text)
        body = batch.json()
        self.assertEqual(set(body), {first, second})
        self.assertEqual(body[first]["status"], "Pending")
        self.assertEqual(body[second]["remains"], 100)

        # A completed order reports zero remains; a partial one reports the rest.
        row = self.rows("SELECT id FROM orders WHERE public_id = ?", (first,))[0]
        connection = sqlite3.connect(str(self.db_path))
        try:
            connection.execute(
                "UPDATE orders SET status = 'completed' WHERE id = ?", (row["id"],)
            )
            connection.execute(
                "UPDATE orders SET status = 'partial', delivered_quantity = 40"
                " WHERE public_id = ?",
                (second,),
            )
            connection.commit()
        finally:
            connection.close()
        refreshed = self.api(key=key, action="status", orders=f"{first},{second}").json()
        self.assertEqual(refreshed[first]["status"], "Completed")
        self.assertEqual(refreshed[first]["remains"], 0)
        self.assertEqual(refreshed[second]["status"], "Partial")
        self.assertEqual(refreshed[second]["remains"], 60)

        too_many = ",".join(f"order-{index}" for index in range(101))
        self.assertIn(
            "at most 100",
            self.api(key=key, action="status", orders=too_many).json()["error"],
        )
        self.assertIn(
            "order or orders is required",
            self.api(key=key, action="status").json()["error"],
        )

    def test_balance_unknown_action_and_bad_key(self) -> None:
        key = self.create_key()["key"]
        self.assertEqual(
            self.api(key=key, action="balance").json(),
            {"balance": "10000.00", "currency": "USD"},
        )
        self.assertIn(
            "unknown action: teleport",
            self.api(key=key, action="teleport").json()["error"],
        )
        self.assertIn(
            "unknown action",
            self.api(key=key).json()["error"],
        )
        self.assertEqual(
            self.api(key="smm_not-a-real-key", action="balance").json(),
            {"error": "invalid or revoked API key"},
        )
        self.assertEqual(
            self.api(action="balance").json(),
            {"error": "invalid or revoked API key"},
        )

    def test_banned_user_key_is_rejected(self) -> None:
        key = self.create_key()["key"]
        banned = self.post(
            "admin",
            f"/admin/users/{self._public_id('alice')}/ban",
            json={"reason": "abuse"},
        )
        self.assertEqual(banned.status_code, 200, banned.text)
        response = self.api(key=key, action="balance")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"error": "account is banned"})

    def test_refill_and_cancel_actions(self) -> None:
        key = self.create_key()["key"]
        public_id = self.service_public_id()
        first = self.api(
            key=key, action="add", service=public_id, link=_TARGET, quantity=250
        ).json()["order"]

        cancelled = self.api(key=key, action="cancel", orders=first)
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        self.assertEqual(cancelled.json(), {"cancel": {first: {"status": "canceled"}}})
        self.assertEqual(
            self.rows("SELECT status FROM orders WHERE public_id = ?", (first,))[0][
                "status"
            ],
            "cancelled",
        )
        unknown = self.api(key=key, action="cancel", orders="missing-order").json()
        self.assertEqual(unknown, {"cancel": {"missing-order": {"error": "order not found"}}})

        # A completed order on a refillable service can be refilled.
        self.patch("admin", "/admin/services/ig_followers", json={"refill_days": 30})
        second = self.api(
            key=key, action="add", service=public_id, link=_TARGET, quantity=250
        ).json()["order"]
        self.post("admin", f"/admin/orders/{second}/complete")
        refill = self.api(key=key, action="refill", order=second)
        self.assertEqual(refill.status_code, 200, refill.text)
        self.assertIn("refill", refill.json())
        self.assertEqual(
            self.rows("SELECT status FROM refill_requests")[0]["status"], "pending"
        )
        again = self.api(key=key, action="refill", order=second)
        self.assertIn("already pending", again.json()["error"])
        self.assertIn(
            "order not found", self.api(key=key, action="refill", order="nope").json()["error"]
        )

    # -- 4. rate limiting --------------------------------------------------
    def test_rate_limit_returns_429_with_retry_after(self) -> None:
        client, _settings = self.rl_app(rate_api_per_min=3)
        try:
            client.cookies.clear()
            signup(client, username="carol")
            created = client.post("/me/api-keys", json={"name": "limited"})
            self.assertEqual(created.status_code, 201, created.text)
            key = created.json()["key"]
            second_key = client.post("/me/api-keys", json={"name": "second"}).json()["key"]

            for _ in range(3):
                allowed = client.post("/api/v2", data={"key": key, "action": "balance"})
                self.assertEqual(allowed.status_code, 200, allowed.text)
                self.assertIn("balance", allowed.json())

            limited = client.post("/api/v2", data={"key": key, "action": "balance"})
            self.assertEqual(limited.status_code, 429, limited.text)
            self.assertEqual(limited.json(), {"error": "rate limit exceeded"})
            self.assertIn("Retry-After", limited.headers)
            self.assertGreaterEqual(int(limited.headers["Retry-After"]), 1)

            # Buckets are per key, so another key still works.
            other = client.post("/api/v2", data={"key": second_key, "action": "balance"})
            self.assertEqual(other.status_code, 200, other.text)
        finally:
            client.__exit__(None, None, None)

    def test_auth_routes_have_their_own_tighter_limit(self) -> None:
        client, _settings = self.rl_app(rate_auth_per_min=2)
        try:
            client.cookies.clear()
            for _ in range(2):
                response = client.post(
                    "/auth/login", json={"identity": "nobody", "password": "wrong"}
                )
                self.assertEqual(response.status_code, 401, response.text)
            limited = client.post(
                "/auth/login", json={"identity": "nobody", "password": "wrong"}
            )
            self.assertEqual(limited.status_code, 429, limited.text)
            self.assertIn("Retry-After", limited.headers)
            # Public routes are not affected by the auth bucket.
            self.assertEqual(client.get("/healthz").status_code, 200)
        finally:
            client.__exit__(None, None, None)

    # -- 5. real client IP -------------------------------------------------
    def test_x_forwarded_for_is_ignored_unless_trusted(self) -> None:
        untrusted, _ = self.rl_app(rate_public_per_min=2)
        try:
            untrusted.cookies.clear()
            for _ in range(2):
                response = untrusted.get(
                    "/services", headers={"X-Forwarded-For": "203.0.113.9"}
                )
                self.assertEqual(response.status_code, 200, response.text)
            # A different forwarded address does NOT get its own bucket.
            blocked = untrusted.get(
                "/services", headers={"X-Forwarded-For": "203.0.113.10"}
            )
            self.assertEqual(blocked.status_code, 429, blocked.text)
            self.assertIn("Retry-After", blocked.headers)
        finally:
            untrusted.__exit__(None, None, None)

        trusted, _ = self.rl_app(
            rate_public_per_min=2, trust_proxy_headers=True
        )
        try:
            trusted.cookies.clear()
            for _ in range(2):
                response = trusted.get(
                    "/services", headers={"X-Forwarded-For": "203.0.113.9"}
                )
                self.assertEqual(response.status_code, 200, response.text)
            blocked = trusted.get(
                "/services", headers={"X-Forwarded-For": "203.0.113.9"}
            )
            self.assertEqual(blocked.status_code, 429, blocked.text)
            other = trusted.get(
                "/services", headers={"X-Forwarded-For": "203.0.113.10, 10.0.0.1"}
            )
            self.assertEqual(other.status_code, 200, other.text)
            # Without the header the socket peer is used, and it has its own bucket.
            self.assertEqual(trusted.get("/services").status_code, 200)
            self.assertEqual(trusted.get("/services").status_code, 200)
            self.assertEqual(trusted.get("/services").status_code, 429)
        finally:
            trusted.__exit__(None, None, None)

    def test_client_ip_helper(self) -> None:
        def make_request(forwarded: str | None = None) -> Request:
            headers = []
            if forwarded is not None:
                headers.append((b"x-forwarded-for", forwarded.encode()))
            return Request(
                {
                    "type": "http",
                    "headers": headers,
                    "client": ("10.1.2.3", 4567),
                }
            )

        self.assertEqual(client_ip(make_request(), trust_proxy=False), "10.1.2.3")
        self.assertEqual(
            client_ip(make_request("203.0.113.9, 10.0.0.1"), trust_proxy=True),
            "203.0.113.9",
        )
        self.assertEqual(client_ip(make_request("  "), trust_proxy=True), "10.1.2.3")
        self.assertEqual(client_ip(make_request(), trust_proxy=True), "10.1.2.3")


if __name__ == "__main__":
    unittest.main()
