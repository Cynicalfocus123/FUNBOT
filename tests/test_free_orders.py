"""Free test orders (quantity 0) and the expanded catalog (task 25)."""

from __future__ import annotations

import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.api import create_app
from app.config import Settings
from app.providers.manual import ManualAdapter
from tests.support import fund, signup


def _settings(tmp: Path, *, test_mode: bool, embed_worker: bool = False) -> Settings:
    return Settings(
        database_path=tmp / "panel.db",
        test_mode=test_mode,
        embed_worker=embed_worker,
        worker_concurrency=2,
        poll_interval_seconds=0.02,
        provider_pace_seconds=0.0,
        provider_pace_jitter_seconds=0.0,
        run_scheduler=False,
        allow_url_expansion=False,
        log_level="WARNING",
    )


class _AppCase(unittest.TestCase):
    """One signed-up, funded customer and a temp database per test."""

    test_mode = False
    embed_worker = False

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "panel.db"
        self.settings = _settings(
            Path(self._tmp.name),
            test_mode=self.test_mode,
            embed_worker=self.embed_worker,
        )
        self.app = create_app(self.settings)
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.client.cookies.clear()
        token = signup(self.client, username="alice")["token"]
        fund(self.db_path, "alice", 10_000_000)
        self.auth = {"Authorization": f"Bearer {token}"}

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self._tmp.cleanup()

    def order(self, quantity: int):
        return self.client.post(
            "/orders",
            json={
                "service_code": "ig_followers",
                "target": "https://www.instagram.com/some.user/",
                "quantity": quantity,
            },
            headers=self.auth,
        )

    def rows(self, statement: str, params: tuple = ()) -> list[sqlite3.Row]:
        connection = sqlite3.connect(str(self.db_path))
        connection.row_factory = sqlite3.Row
        try:
            return connection.execute(statement, params).fetchall()
        finally:
            connection.close()

    def balance(self) -> int:
        row = self.rows(
            "SELECT balance_cents FROM users WHERE username = 'alice'"
        )[0]
        return int(row["balance_cents"])


class FreeOrderDisabledTests(_AppCase):
    """With SMM_TEST_MODE off, quantity 0 is just another out-of-range value."""

    test_mode = False

    def test_zero_quantity_is_rejected_by_order_and_quote(self) -> None:
        before = self.balance()
        order = self.order(0)
        self.assertEqual(order.status_code, 422, order.text)
        self.assertEqual(
            order.json()["detail"],
            "quantity must be between 100 and 100000 for ig_followers",
        )

        quote = self.client.get(
            "/services/ig_followers/quote?quantity=0", headers=self.auth
        )
        self.assertEqual(quote.status_code, 422, quote.text)
        self.assertEqual(
            quote.json()["detail"],
            "quantity must be between 100 and 100000 for ig_followers",
        )

        self.assertEqual(len(self.rows("SELECT id FROM orders")), 0)
        self.assertEqual(self.balance(), before)


class FreeOrderEnabledTests(_AppCase):
    """With SMM_TEST_MODE on, quantity 0 runs and completes for free."""

    test_mode = True
    embed_worker = True

    def _wait_completed(self, public_id: str, timeout: float = 5.0) -> dict:
        deadline = time.monotonic() + timeout
        last: dict = {}
        while time.monotonic() < deadline:
            response = self.client.get(f"/me/orders/{public_id}", headers=self.auth)
            self.assertEqual(response.status_code, 200, response.text)
            last = response.json()
            if last["status"] == "completed":
                return last
            time.sleep(0.02)
        self.fail(f"order {public_id} never completed; last={last}")

    def test_zero_quantity_runs_the_full_pipeline_for_free(self) -> None:
        before_balance = self.balance()
        before_transactions = len(
            self.rows("SELECT id FROM wallet_transactions")
        )

        quote = self.client.get(
            "/services/ig_followers/quote?quantity=0", headers=self.auth
        )
        self.assertEqual(quote.status_code, 200, quote.text)
        self.assertEqual(quote.json()["charge_cents"], 0)

        created = self.order(0)
        self.assertEqual(created.status_code, 202, created.text)
        body = created.json()
        self.assertEqual(body["quantity"], 0)
        self.assertEqual(body["charge_cents"], 0)
        self.assertEqual(body["refunded_cents"], 0)

        completed = self._wait_completed(body["id"])
        self.assertEqual(completed["quantity"], 0)
        self.assertEqual(completed["charge_cents"], 0)
        self.assertEqual(completed["refunded_cents"], 0)
        self.assertTrue(str(completed["provider_ref"]).startswith("test-"))

        # No wallet charge and no extra journal row.
        self.assertEqual(self.balance(), before_balance)
        self.assertEqual(
            len(self.rows("SELECT id FROM wallet_transactions")),
            before_transactions,
        )
        stored = self.rows(
            "SELECT quantity FROM orders WHERE public_id = ?", (body["id"],)
        )[0]
        self.assertEqual(int(stored["quantity"]), 0)

        events = self.client.get(f"/orders/{body['id']}/events").json()
        self.assertIn("completed", [event["kind"] for event in events])


class ManualZeroQuantityTests(unittest.IsolatedAsyncioTestCase):
    """The manual adapter accepts a zero-quantity test order immediately."""

    async def test_zero_quantity_is_an_immediate_success(self) -> None:
        adapter = ManualAdapter()
        order = SimpleNamespace(public_id="0123456789abcdef", quantity=0)
        result = await adapter.deliver(order, SimpleNamespace(code="ig_followers"))
        self.assertTrue(result.accepted)
        self.assertFalse(result.deferred)
        self.assertEqual(result.provider_ref, "test-0123456789")
        self.assertEqual(result.message, "free test delivery (quantity 0)")


class ExpandedCatalogTests(unittest.TestCase):
    """The new services are seeded with the requested catalog values."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "panel.db"
        self.settings = _settings(Path(self._tmp.name), test_mode=False)
        self.app = create_app(self.settings)
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self._tmp.cleanup()

    def test_new_services_exist_with_the_requested_values(self) -> None:
        response = self.client.get("/services")
        self.assertEqual(response.status_code, 200, response.text)
        services = {row["code"]: row for row in response.json()}

        expected = {
            "ig_post_views": ("instagram", "post", 100, 500_000, 8),
            "ig_reels_views": ("instagram", "post", 250, 1_000_000, 9),
            "tt_likes": ("tiktok", "video", 250, 500_000, 60),
            "yt_views": ("youtube", "video", 1_000, 1_000_000, 8),
            "sc_followers": ("snapchat", "profile", 100, 100_000, 150),
            "sc_story_views": ("snapchat", "profile", 250, 1_000_000, 25),
        }
        for code, (platform, kind, min_q, max_q, price) in expected.items():
            with self.subTest(code=code):
                row = services[code]
                self.assertEqual(row["platform"], platform)
                self.assertEqual(row["target_kind"], kind)
                self.assertEqual(row["min_quantity"], min_q)
                self.assertEqual(row["max_quantity"], max_q)
                self.assertEqual(row["price_per_1000_cents"], price)

        connection = sqlite3.connect(str(self.db_path))
        try:
            providers = {
                row[0]: row[1]
                for row in connection.execute(
                    "SELECT code, provider_code FROM services"
                )
            }
        finally:
            connection.close()
        for code in expected:
            self.assertEqual(providers[code], "manual")


if __name__ == "__main__":
    unittest.main()
