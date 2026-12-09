"""Wallet: order charging, refunds, deposit requests and "my orders"."""

from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import create_app
from app.auth.accounts import create_user
from app.config import Settings
from app.db import Database
from app.models import (
    OrderStatus,
    Platform,
    ResolvedTarget,
    Service,
    TargetKind,
    WalletKind,
)
from app.queue_manager import QueueManager
from app.wallet import InsufficientFunds, apply as wallet_apply, order_charge_cents
from tests.support import execute, fetchone, fund, promote, signup, user_id

_ORDER_BODY = {
    "service_code": "ig_followers",
    "target": "https://www.instagram.com/some.user/",
    "quantity": 250,
}
# ig_followers costs 120 cents / 1000 units; 250 units round up to 30 cents.
_ORDER_COST = 30


def _result(response) -> dict:
    return response.json()


class WalletApiTests(unittest.TestCase):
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

    # -- helpers -----------------------------------------------------------
    def balance(self, username: str = "alice") -> int:
        row = fetchone(
            self.db_path,
            "SELECT balance_cents FROM users WHERE username = ?",
            (username,),
        )
        assert row is not None
        return int(row["balance_cents"])

    def order_row(self, public_id: str):
        return fetchone(
            self.db_path,
            "SELECT * FROM orders WHERE public_id = ?",
            (public_id,),
        )

    def wallet_rows(self, username: str = "alice"):
        connection = sqlite3.connect(str(self.db_path))
        connection.row_factory = sqlite3.Row
        try:
            return connection.execute(
                "SELECT wt.* FROM wallet_transactions wt"
                " JOIN users u ON u.id = wt.user_id WHERE u.username = ? ORDER BY wt.id",
                (username,),
            ).fetchall()
        finally:
            connection.close()

    def create_order(self, **overrides):
        body = dict(_ORDER_BODY)
        body.update(overrides)
        return self.client.post("/orders", json=body)

    # -- tests -------------------------------------------------------------
    def test_order_charges_exactly_the_formula_amount(self) -> None:
        self.assertEqual(order_charge_cents(120, 250), 30)
        before = self.balance()

        response = self.create_order()
        self.assertEqual(response.status_code, 202, response.text)
        order = _result(response)
        self.assertEqual(order["charge_cents"], _ORDER_COST)
        self.assertEqual(order["refunded_cents"], 0)
        self.assertEqual(self.balance(), before - _ORDER_COST)

        row = self.order_row(order["id"])
        assert row is not None
        self.assertEqual(row["user_id"], self.alice_id)

        rows = [r for r in self.wallet_rows() if r["order_id"] == row["id"]]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "order_charge")
        self.assertEqual(rows[0]["amount_cents"], -_ORDER_COST)
        self.assertEqual(rows[0]["balance_after_cents"], self.balance())

    def test_insufficient_balance_is_402_and_creates_no_order(self) -> None:
        signup(self.client, username="bob")
        bob_id = user_id(self.db_path, "bob")
        fund(self.db_path, "bob", 10)  # order costs 30

        response = self.create_order()
        self.assertEqual(response.status_code, 402, response.text)
        self.assertIn("10", response.json()["detail"])

        count = fetchone(
            self.db_path, "SELECT COUNT(*) AS n FROM orders WHERE user_id = ?", (bob_id,)
        )
        self.assertEqual(count["n"], 0)
        self.assertEqual(self.balance("bob"), 10)

    def test_idempotent_replay_charges_once(self) -> None:
        before = self.balance()
        headers = {"Idempotency-Key": "retry-me"}
        first = self.client.post("/orders", json=_ORDER_BODY, headers=headers)
        second = self.client.post("/orders", json=_ORDER_BODY, headers=headers)

        self.assertEqual(first.status_code, 202, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(first.json()["id"], second.json()["id"])
        self.assertEqual(self.balance(), before - _ORDER_COST)

        rows = [r for r in self.wallet_rows() if r["kind"] == "order_charge"]
        self.assertEqual(len(rows), 1)

    def test_customer_cancel_refunds_in_full(self) -> None:
        before = self.balance()
        created = self.create_order()
        self.assertEqual(created.status_code, 202, created.text)
        public_id = created.json()["id"]
        self.assertEqual(self.balance(), before - _ORDER_COST)

        cancelled = self.client.post(f"/me/orders/{public_id}/cancel")
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        body = cancelled.json()
        self.assertEqual(body["status"], "cancelled")
        self.assertEqual(body["refunded_cents"], _ORDER_COST)
        self.assertEqual(body["charge_cents"], _ORDER_COST)
        self.assertEqual(self.balance(), before)

        refunds = [r for r in self.wallet_rows() if r["kind"] == "refund"]
        self.assertEqual(len(refunds), 1)
        self.assertEqual(refunds[0]["amount_cents"], _ORDER_COST)

    def test_cannot_cancel_a_non_pending_order(self) -> None:
        created = self.create_order()
        public_id = created.json()["id"]
        execute(
            self.db_path,
            "UPDATE orders SET status = 'completed' WHERE public_id = ?",
            (public_id,),
        )
        response = self.client.post(f"/me/orders/{public_id}/cancel")
        self.assertEqual(response.status_code, 409, response.text)

    def test_users_cannot_see_or_cancel_each_others_orders(self) -> None:
        created = self.create_order()
        public_id = created.json()["id"]

        signup(self.client, username="bob")
        fund(self.db_path, "bob", 1_000)

        self.assertEqual(self.client.get(f"/me/orders/{public_id}").status_code, 404)
        self.assertEqual(
            self.client.post(f"/me/orders/{public_id}/cancel").status_code, 404
        )

        listing = self.client.get("/me/orders").json()
        self.assertEqual(listing["orders"], [])
        self.assertEqual(listing["counts"]["all"], 0)

    def test_deposit_request_is_pending_and_does_not_change_balance(self) -> None:
        before = self.balance()
        response = self.client.post(
            "/me/deposits",
            json={"amount_cents": 500, "method": "bank transfer", "reference": "TX-1"},
        )
        self.assertEqual(response.status_code, 201, response.text)
        deposit = response.json()
        self.assertEqual(deposit["status"], "pending")
        self.assertEqual(deposit["amount_cents"], 500)
        self.assertEqual(self.balance(), before)

        listed = self.client.get("/me/deposits").json()
        self.assertEqual([d["id"] for d in listed], [deposit["id"]])

        too_small = self.client.post(
            "/me/deposits", json={"amount_cents": 50, "method": "bank transfer"}
        )
        self.assertEqual(too_small.status_code, 422, too_small.text)

    def test_wallet_endpoint_matches_balance_and_journal(self) -> None:
        self.create_order()
        wallet = self.client.get("/me/wallet")
        self.assertEqual(wallet.status_code, 200, wallet.text)
        body = wallet.json()
        self.assertEqual(body["balance_cents"], self.balance())
        self.assertGreaterEqual(len(body["transactions"]), 2)
        self.assertEqual(body["transactions"][0]["balance_after_cents"], self.balance())

    def test_every_balance_change_has_a_consistent_journal_row(self) -> None:
        self.create_order()
        created = self.create_order()
        self.client.post(f"/me/orders/{created.json()['id']}/cancel")

        rows = self.wallet_rows()
        running = 0
        for row in rows:
            running += int(row["amount_cents"])
            self.assertEqual(int(row["balance_after_cents"]), running)
        self.assertEqual(running, self.balance())

    def test_my_orders_filters_counts_and_search(self) -> None:
        first = self.create_order()
        second = self.create_order()
        third = self.create_order()
        ids = [first.json()["id"], second.json()["id"], third.json()["id"]]

        self.client.post(f"/me/orders/{ids[0]}/cancel")
        execute(
            self.db_path,
            "UPDATE orders SET status = 'completed' WHERE public_id = ?",
            (ids[1],),
        )

        all_orders = self.client.get("/me/orders").json()
        self.assertEqual(all_orders["counts"]["all"], 3)
        self.assertEqual(all_orders["counts"]["pending"], 1)
        self.assertEqual(all_orders["counts"]["cancelled"], 1)
        self.assertEqual(all_orders["counts"]["completed"], 1)
        self.assertEqual(all_orders["counts"]["refunds"], 1)

        pending = self.client.get("/me/orders?status=pending").json()
        self.assertEqual([o["id"] for o in pending["orders"]], [ids[2]])

        refunds = self.client.get("/me/orders?status=refunds").json()
        self.assertEqual([o["id"] for o in refunds["orders"]], [ids[0]])

        by_id = self.client.get(f"/me/orders?search={ids[1]}").json()
        self.assertEqual([o["id"] for o in by_id["orders"]], [ids[1]])

        by_service = self.client.get("/me/orders?search=Instagram").json()
        self.assertEqual(by_service["counts"]["all"], 3)

        invalid = self.client.get("/me/orders?status=nonsense")
        self.assertEqual(invalid.status_code, 422, invalid.text)

    def test_cross_customer_reads_require_admin(self) -> None:
        public_id = self.create_order().json()["id"]

        forbidden = self.client.get("/orders")
        self.assertEqual(forbidden.status_code, 403, forbidden.text)
        self.assertEqual(
            self.client.get(f"/orders/{public_id}").status_code, 403
        )

        promote(self.db_path, "alice")
        self.assertEqual(self.client.get("/orders").status_code, 200)
        self.assertEqual(self.client.get(f"/orders/{public_id}").status_code, 200)

    def test_unauthenticated_order_creation_is_401(self) -> None:
        self.client.cookies.clear()
        self.assertEqual(self.create_order().status_code, 401)


class WalletLedgerTests(unittest.IsolatedAsyncioTestCase):
    """Direct queue/wallet tests for refunds and the no-overdraw invariant."""

    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "ledger.db"
        self.settings = Settings(
            database_path=self.db_path,
            embed_worker=False,
            allow_url_expansion=False,
            max_attempts=1,
            log_level="WARNING",
        )
        self.db = Database(self.db_path)
        await self.db.migrate()
        self.queue = QueueManager(self.db, self.settings)
        async with self.db.transaction() as conn:
            self.user_id = await create_user(
                conn,
                username="alice",
                email="alice@example.com",
                password_hash="not-a-real-hash",
            )

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self._tmp.cleanup()

    def service(self, price_per_1000_cents: int = 1000) -> Service:
        return Service(
            code="ig_followers",
            platform=Platform.INSTAGRAM,
            target_kind=TargetKind.PROFILE,
            name="Instagram Followers",
            description="",
            min_quantity=1,
            max_quantity=1_000_000,
            price_per_1000_cents=price_per_1000_cents,
            provider_code="manual",
        )

    def target(self) -> ResolvedTarget:
        return ResolvedTarget(
            platform=Platform.INSTAGRAM,
            kind=TargetKind.PROFILE,
            platform_id="someone",
            canonical_url="https://www.instagram.com/someone/",
            raw_url="https://www.instagram.com/someone/",
            username="someone",
        )

    async def fund(self, amount_cents: int) -> None:
        async with self.db.transaction() as conn:
            await wallet_apply(
                conn, self.user_id, amount_cents, WalletKind.DEPOSIT, note="test funding"
            )

    async def balance(self) -> int:
        row = await self.db.fetchone(
            "SELECT balance_cents FROM users WHERE id = ?", (self.user_id,)
        )
        assert row is not None
        return int(row["balance_cents"])

    async def place(self, db, queue, service, quantity=1000):
        charge = order_charge_cents(service.price_per_1000_cents, quantity)
        async with db.transaction() as conn:
            await wallet_apply(
                conn,
                self.user_id,
                -charge,
                WalletKind.ORDER_CHARGE,
                note="test order",
            )
            order, _ = await queue.enqueue_charged(
                conn,
                user_id=self.user_id,
                charge_cents=charge,
                service=service,
                target=self.target(),
                quantity=quantity,
            )
        return order

    async def fetch_order(self, order_id: int):
        row = await self.db.fetchone("SELECT * FROM orders WHERE id = ?", (order_id,))
        assert row is not None
        return row

    async def test_concurrent_orders_cannot_overdraw(self) -> None:
        service = self.service(price_per_1000_cents=120)
        await self.fund(30)  # exactly one 250-unit order at 30 cents

        other_db = Database(self.db_path)
        await other_db.connect()
        other_queue = QueueManager(other_db, self.settings)
        try:
            results = await asyncio.gather(
                self.place(self.db, self.queue, service, quantity=250),
                self.place(other_db, other_queue, service, quantity=250),
                return_exceptions=True,
            )
        finally:
            await other_db.close()

        failures = [r for r in results if isinstance(r, Exception)]
        successes = [r for r in results if not isinstance(r, Exception)]
        self.assertEqual(len(successes), 1, results)
        self.assertEqual(len(failures), 1, results)
        self.assertIsInstance(failures[0], InsufficientFunds)

        count = await self.db.fetchone("SELECT COUNT(*) AS n FROM orders")
        self.assertEqual(count["n"], 1)
        self.assertEqual(await self.balance(), 0)

    async def test_failed_order_is_refunded(self) -> None:
        service = self.service()
        await self.fund(1000)
        order = await self.place(self.db, self.queue, service)
        self.assertEqual(await self.balance(), 0)

        await self.queue.claim("worker")
        status = await self.queue.fail(order.id, "permanent rejection", retryable=False)
        self.assertIs(status, OrderStatus.FAILED)

        row = await self.fetch_order(order.id)
        self.assertEqual(row["refunded_cents"], 1000)
        self.assertEqual(await self.balance(), 1000)

    async def test_dead_letter_is_refunded(self) -> None:
        service = self.service()
        await self.fund(1000)
        order = await self.place(self.db, self.queue, service)
        await self.queue.claim("worker")

        status = await self.queue.fail(order.id, "retry exhausted", retryable=True)
        self.assertIs(status, OrderStatus.DEAD_LETTER)

        row = await self.fetch_order(order.id)
        self.assertEqual(row["refunded_cents"], 1000)
        self.assertEqual(await self.balance(), 1000)

    async def test_partial_refund_math(self) -> None:
        service = self.service(price_per_1000_cents=1000)
        await self.fund(5000)
        order = await self.place(self.db, self.queue, service, quantity=1000)
        self.assertEqual(await self.balance(), 4000)

        await self.queue.mark_partial(order.id, 400)

        row = await self.fetch_order(order.id)
        self.assertEqual(row["status"], OrderStatus.PARTIAL.value)
        self.assertEqual(row["delivered_quantity"], 400)
        self.assertEqual(row["refunded_cents"], 600)  # ceil(1000 * 400 / 1000) = 400 paid
        self.assertEqual(await self.balance(), 4600)

    async def test_refunded_never_exceeds_charge(self) -> None:
        service = self.service()
        await self.fund(1000)
        order = await self.place(self.db, self.queue, service)
        await self.queue.claim("worker")
        await self.queue.fail(order.id, "permanent", retryable=False)

        await self.queue.mark_partial(order.id, 100)
        row = await self.fetch_order(order.id)
        self.assertEqual(row["refunded_cents"], row["charge_cents"])
        self.assertLessEqual(row["refunded_cents"], row["charge_cents"])
        self.assertEqual(await self.balance(), 1000)


if __name__ == "__main__":
    unittest.main()
