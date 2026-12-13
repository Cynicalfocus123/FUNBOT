"""Admin support search: same ids, one search box and fast lookups.

The heavy tests bulk-insert 5,000 orders and 5,000 payments through SQLite so
the LIKE/TOTAL paths are exercised at a realistic size.
"""

from __future__ import annotations

import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import quote

from fastapi.testclient import TestClient

from app.api import create_app
from app.config import Settings
from app.util import iso
from tests.support import fund, signup, signup_admin, user_id

_BULK_SIZE = 5_000


def urlq(value: object) -> str:
    return quote(str(value), safe="")


class AdminSearchTests(unittest.TestCase):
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
        self.tokens["bulk"] = signup(self.client, username="bulk")["token"]
        fund(self.db_path, "alice", 10_000_000)
        self.alice_id = user_id(self.db_path, "alice")
        self.bulk_id = user_id(self.db_path, "bulk")
        self.admin_public = self.public_id("admin")
        self.alice_public = self.public_id("alice")

        # Two real orders through the API (exactly the ids customers see).
        self.orders = []
        for quantity in (250, 1000):
            response = self.post(
                "alice",
                "/orders",
                json={
                    "service_code": "ig_followers",
                    "target": "https://www.instagram.com/some.user/",
                    "quantity": quantity,
                },
            )
            self.assertEqual(response.status_code, 202, response.text)
            self.orders.append(response.json())
        self.first_order = self.orders[0]["id"]
        self.second_order = self.orders[1]["id"]
        self.execute(
            "UPDATE orders SET provider_ref = 'PROV-XYZ' WHERE public_id = ?",
            (self.first_order,),
        )

        # One real payment through the API.
        self.patch(
            "admin",
            "/admin/payment-methods/bank_transfer",
            json={
                "instructions": "Bank: MSTAR\nAccount: 000-000",
                "min_cents": 100,
                "enabled": True,
            },
        )
        deposit = self.post(
            "alice",
            "/me/deposits",
            json={
                "amount_cents": 5000,
                "method_code": "bank_transfer",
                "reference": "REF-ALPHA",
            },
        )
        self.assertEqual(deposit.status_code, 201, deposit.text)
        self.deposit = deposit.json()

        # A ticket so the tickets group and the user drawer have data.
        ticket = self.post(
            "alice",
            "/me/tickets",
            json={
                "subject": "Payment not showing",
                "category": "payment",
                "body": "I sent the transfer with REF-ALPHA yesterday.",
            },
        )
        self.assertEqual(ticket.status_code, 201, ticket.text)
        self.ticket = ticket.json()

        self.bulk_insert()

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

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.db_path))
        connection.row_factory = sqlite3.Row
        return connection

    def rows(self, statement: str, params: tuple = ()):
        connection = self.connect()
        try:
            return connection.execute(statement, params).fetchall()
        finally:
            connection.close()

    def execute(self, statement: str, params: tuple = ()) -> None:
        connection = self.connect()
        try:
            connection.execute(statement, params)
            connection.commit()
        finally:
            connection.close()

    def public_id(self, username: str) -> str:
        row = self.rows("SELECT public_id FROM users WHERE username = ?", (username,))[0]
        return row["public_id"]

    def bulk_insert(self) -> None:
        now = iso()
        orders = [
            (
                f"bulk{i:05d}", "instagram", "ig_followers", "bulk", 
                "https://www.instagram.com/bulk/", "bulk", "profile", 100,
                "pending", 5, now, now, now, self.bulk_id,
            )
            for i in range(_BULK_SIZE)
        ]
        deposits = [
            (
                f"F-{20000 + i}", self.bulk_id, 1000, "bank transfer",
                "bank_transfer", f"BULK-{i:05d}", "pending", now,
            )
            for i in range(_BULK_SIZE)
        ]
        connection = self.connect()
        try:
            connection.executemany(
                "INSERT INTO orders (public_id, platform, service_code, target_input,"
                " target_url, target_id, target_kind, quantity, status, max_attempts,"
                " next_attempt_at, created_at, updated_at, user_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                orders,
            )
            connection.executemany(
                "INSERT INTO deposit_requests (public_id, user_id, amount_cents, method,"
                " method_code, reference, status, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                deposits,
            )
            connection.commit()
        finally:
            connection.close()

    # -- 1/2. orders and ids -----------------------------------------------
    def test_find_order_by_short_full_username_and_email(self) -> None:
        short = self.first_order[:10]
        for term in (
            f"#{short}", short, self.first_order, self.first_order.upper()
        ):
            with self.subTest(term=term):
                response = self.get(
                    "admin", "/admin/orders?search=" + urlq(term)
                )
                self.assertEqual(response.status_code, 200, response.text)
                body = response.json()
                self.assertEqual(body["total"], 1, body)
                self.assertEqual(body["orders"][0]["public_id"], self.first_order)
                self.assertEqual(
                    body["orders"][0]["short_id"], "#" + self.first_order[:10]
                )

        for who in ("Alice", "alice@EXAMPLE.com", self.alice_public):
            with self.subTest(user=who):
                body = self.get("admin", "/admin/orders?user=" + urlq(who)).json()
                self.assertEqual(body["total"], 2, body)
                self.assertEqual(
                    sorted(row["public_id"] for row in body["orders"]),
                    sorted((self.first_order, self.second_order)),
                )

        provider = self.get("admin", "/admin/orders?search=PROV-XYZ").json()
        self.assertEqual(provider["total"], 1)
        self.assertEqual(provider["orders"][0]["public_id"], self.first_order)

        service = self.get(
            "admin", "/admin/orders?search=" + urlq("Instagram Followers")
        ).json()
        self.assertEqual(service["total"], _BULK_SIZE + 2)

    # -- 3. payments --------------------------------------------------------
    def test_find_payment_by_id_reference_and_email(self) -> None:
        public_id = self.deposit["public_id"]
        for term in (public_id, public_id[2:]):
            with self.subTest(term=term):
                body = self.get("admin", "/admin/deposits?q=" + urlq(term)).json()
                self.assertEqual(body["total"], 1, body)
                self.assertEqual(body["deposits"][0]["public_id"], public_id)

        for term in ("REF-ALPHA", "ALICE@example.COM"):
            with self.subTest(term=term):
                body = self.get("admin", "/admin/deposits?q=" + urlq(term)).json()
                self.assertEqual(body["total"], 1, body)
                self.assertEqual(body["deposits"][0]["public_id"], public_id)

        method = self.get("admin", "/admin/deposits?method_code=bank_transfer").json()
        self.assertEqual(method["total"], _BULK_SIZE + 1)
        row = self.get(
            "admin",
            "/admin/deposits?method_code=bank_transfer&q=" + urlq(public_id),
        ).json()["deposits"][0]
        for field in (
            "email", "added_cents", "bonus_cents", "decided_by", "decided_at", "note"
        ):
            self.assertIn(field, row)
        self.assertEqual(row["email"], "alice@example.com")

    # -- 4. wallet ----------------------------------------------------------
    def test_find_wallet_row_by_t_id(self) -> None:
        row = self.rows(
            "SELECT w.id FROM wallet_transactions w JOIN users u ON u.id = w.user_id"
            " WHERE u.username = 'alice' ORDER BY w.id LIMIT 1"
        )[0]
        transaction_id = int(row["id"])
        body = self.get(
            "admin", "/admin/wallet-transactions?q=" + urlq(f"T-{transaction_id}")
        ).json()
        self.assertEqual(body["transactions"][0]["id"], transaction_id)
        self.assertEqual(body["transactions"][0]["t_id"], f"T-{transaction_id}")

        by_raw = self.get(
            "admin", "/admin/wallet-transactions?q=" + urlq(transaction_id)
        ).json()
        self.assertEqual(by_raw["transactions"][0]["id"], transaction_id)

        user_rows = self.get(
            "admin", "/admin/wallet-transactions?user=alice"
        ).json()
        self.assertGreaterEqual(user_rows["total"], 3)
        self.assertEqual(user_rows["transactions"][0]["username"], "alice")

    # -- 5. one search box --------------------------------------------------
    def test_global_search_groups_and_puts_exact_ids_first(self) -> None:
        response = self.get("admin", "/admin/search?q=" + urlq(self.first_order))
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(
            set(body),
            {"users", "orders", "payments", "wallet_transactions", "tickets"},
        )
        self.assertTrue(body["orders"])
        self.assertTrue(body["orders"][0]["exact"])
        self.assertEqual(body["orders"][0]["public_id"], self.first_order)

        payment = self.get(
            "admin", "/admin/search?q=" + urlq(self.deposit["public_id"])
        ).json()
        self.assertTrue(payment["payments"][0]["exact"])
        self.assertEqual(payment["payments"][0]["public_id"], self.deposit["public_id"])

        user = self.get("admin", "/admin/search?q=alice").json()
        self.assertTrue(user["users"])
        self.assertEqual(user["users"][0]["username"], "alice")
        self.assertGreaterEqual(len(user["orders"]), 2)

        ticket = self.get(
            "admin", "/admin/search?q=" + urlq(self.ticket["public_id"])
        ).json()
        self.assertTrue(ticket["tickets"])
        self.assertTrue(ticket["tickets"][0]["exact"])

        wallet_row = self.rows(
            "SELECT w.id FROM wallet_transactions w JOIN users u ON u.id = w.user_id"
            " WHERE u.username = 'alice' ORDER BY w.id LIMIT 1"
        )[0]
        wallet = self.get(
            "admin", "/admin/search?q=" + urlq(f"T-{int(wallet_row['id'])}")
        ).json()
        self.assertTrue(wallet["wallet_transactions"])
        self.assertTrue(wallet["wallet_transactions"][0]["exact"])

        short = self.get(
            "admin", "/admin/search?q=" + urlq("#" + self.first_order[:10])
        ).json()
        self.assertEqual(short["orders"][0]["public_id"], self.first_order)

        too_short = self.get("admin", "/admin/search?q=a")
        self.assertEqual(too_short.status_code, 422, too_short.text)
        self.assertEqual(self.get("admin", "/admin/search?q=" + "x" * 101).status_code, 422)

    # -- 8. LIKE escaping ---------------------------------------------------
    def test_percent_and_underscore_do_not_match_everything(self) -> None:
        self.execute(
            "INSERT INTO wallet_transactions (user_id, kind, amount_cents,"
            " balance_after_cents, note, created_at)"
            " VALUES (?, 'admin_credit', 0, 0, ?, ?)",
            (self.alice_id, "fee 5% applied_marker", iso()),
        )
        self.execute(
            "INSERT INTO wallet_transactions (user_id, kind, amount_cents,"
            " balance_after_cents, note, created_at)"
            " VALUES (?, 'admin_credit', 0, 0, 'fee 5X applied_marker', ?)",
            (self.alice_id, iso()),
        )
        self.execute(
            "INSERT INTO wallet_transactions (user_id, kind, amount_cents,"
            " balance_after_cents, note, created_at)"
            " VALUES (?, 'admin_credit', 0, 0, 'A_B', ?)",
            (self.alice_id, iso()),
        )
        self.execute(
            "INSERT INTO wallet_transactions (user_id, kind, amount_cents,"
            " balance_after_cents, note, created_at)"
            " VALUES (?, 'admin_credit', 0, 0, 'AXB', ?)",
            (self.alice_id, iso()),
        )
        literal = self.get(
            "admin", "/admin/wallet-transactions?q=5%25"
        ).json()
        self.assertEqual(literal["total"], 1, literal)
        self.assertEqual(literal["transactions"][0]["note"], "fee 5% applied_marker")

        # "%" and "_" are literals, so they only match the row that contains
        # them, never the whole table.
        self.assertEqual(
            self.get("admin", "/admin/orders?search=%25").json()["total"], 0
        )
        self.assertEqual(
            self.get("admin", "/admin/deposits?q=%25").json()["total"], 0
        )
        percent_wallet = self.get(
            "admin", "/admin/wallet-transactions?q=%25"
        ).json()
        self.assertEqual(percent_wallet["total"], 1, percent_wallet)
        # "A_B" must match exactly A_B, not AXB (which an unescaped "_" would
        # also match).
        underscore_wallet = self.get(
            "admin", "/admin/wallet-transactions?q=A_B"
        ).json()
        self.assertEqual(underscore_wallet["total"], 1, underscore_wallet)
        self.assertEqual(underscore_wallet["transactions"][0]["note"], "A_B")

    # -- 9/10. totals, pagination, speed ------------------------------------
    def test_totals_pagination_and_5000_row_lookups_are_fast(self) -> None:
        started = time.monotonic()
        first = self.get("admin", "/admin/orders?limit=3&offset=0").json()
        second = self.get("admin", "/admin/orders?limit=3&offset=3").json()
        deposits = self.get("admin", "/admin/deposits?limit=2&offset=0").json()
        wallet = self.get("admin", "/admin/wallet-transactions?limit=2").json()
        elapsed = time.monotonic() - started

        self.assertEqual(first["total"], _BULK_SIZE + 2)
        self.assertEqual(len(first["orders"]), 3)
        self.assertEqual(len(second["orders"]), 3)
        ids_first = {row["public_id"] for row in first["orders"]}
        ids_second = {row["public_id"] for row in second["orders"]}
        self.assertFalse(ids_first & ids_second)

        self.assertEqual(deposits["total"], _BULK_SIZE + 1)
        self.assertEqual(len(deposits["deposits"]), 2)
        self.assertEqual(
            sum(deposits["counts"].values()), _BULK_SIZE + 1
        )
        self.assertIn("pending", deposits["counts"])
        self.assertIn("approved", deposits["counts"])
        self.assertIn("rejected", deposits["counts"])

        self.assertGreaterEqual(wallet["total"], 3)
        self.assertEqual(len(wallet["transactions"]), 2)
        self.assertLess(elapsed, 5.0, f"search endpoints took {elapsed:.2f}s")

        exact = self.get(
            "admin", "/admin/orders?search=bulk04999"
        ).json()
        self.assertEqual(exact["total"], 1)

    # -- 6. user drawer tabs ------------------------------------------------
    def test_user_drawer_tabs_are_paginated_and_counted(self) -> None:
        orders = self.get(
            "admin",
            f"/admin/users/{self.alice_public}?tab=orders&limit=25&offset=0",
        ).json()
        self.assertEqual(orders["counts"]["orders"], 2)
        self.assertEqual(orders["total"], 2)
        self.assertEqual(len(orders["items"]), 2)
        self.assertEqual(orders["tab"], "orders")
        self.assertEqual(orders["items"][0]["short_id"], "#" + orders["items"][0]["public_id"][:10])

        payments = self.get(
            "admin",
            f"/admin/users/{self.alice_public}?tab=payments&limit=25&offset=0",
        ).json()
        self.assertEqual(payments["total"], 1)
        self.assertEqual(payments["items"][0]["public_id"], self.deposit["public_id"])

        wallet = self.get(
            "admin",
            f"/admin/users/{self.alice_public}?tab=wallet&limit=2&offset=0",
        ).json()
        self.assertGreaterEqual(wallet["total"], 3)
        self.assertEqual(len(wallet["items"]), 2)
        self.assertTrue(wallet["items"][0]["t_id"].startswith("T-"))

        tickets = self.get(
            "admin",
            f"/admin/users/{self.alice_public}?tab=tickets&limit=25&offset=0",
        ).json()
        self.assertEqual(tickets["total"], 1)
        self.assertEqual(tickets["items"][0]["public_id"], self.ticket["public_id"])

        invalid = self.get(
            "admin", f"/admin/users/{self.alice_public}?tab=nonsense"
        )
        self.assertEqual(invalid.status_code, 422, invalid.text)

    # -- access control -----------------------------------------------------
    def test_customers_get_403_on_every_new_endpoint(self) -> None:
        endpoints = [
            "/admin/search?q=alice",
            "/admin/wallet-transactions",
            f"/admin/orders/{self.first_order}",
            f"/admin/deposits/{self.deposit['id']}",
        ]
        for url in endpoints:
            with self.subTest(url=url):
                self.assertEqual(self.get("alice", url).status_code, 403)

        self.client.cookies.clear()
        self.assertEqual(
            self.client.get("/admin/search?q=alice").status_code, 401
        )


if __name__ == "__main__":
    unittest.main()
