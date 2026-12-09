"""Provider sync: SMM v2 adapter, delivery fallback, polling, catalog import."""

from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs

import httpx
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
from app.provider_sync import check_balance, poll_open_orders, sync_services
from app.providers.base import DeliveryResult, ProviderAdapter, ProviderError
from app.providers.registry import AdapterRegistry
from app.providers.smm_v2 import SmmV2Adapter, amount_to_cents, map_status
from app.queue_manager import QueueManager
from app.util import iso
from app.wallet import apply as wallet_apply
from app.worker import WorkerPool
from tests.support import execute, fetchone, signup_admin

SECRET = "SECRET-PROVIDER-KEY-123"


class FakeSmmServer:
    """Minimal stateful fake of the common SMM panel API."""

    def __init__(self) -> None:
        self.requests: list[dict[str, str]] = []
        self.service_list: list[dict] = []
        self.add_response: dict = {"order": 9001}
        self.status_data: dict[str, dict] = {}
        self.balance = "12.34"
        self.error: str | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        form = {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
        self.requests.append(form)
        action = form.get("action", "")
        if self.error:
            return httpx.Response(200, json={"error": self.error})
        if action == "services":
            return httpx.Response(200, json=self.service_list)
        if action == "add":
            return httpx.Response(200, json=self.add_response)
        if action == "status":
            if "orders" in form:
                ids = form["orders"].split(",")
                return httpx.Response(
                    200,
                    json={
                        "data": {
                            ref: self.status_data.get(ref, {"status": "Pending"})
                            for ref in ids
                        }
                    },
                )
            ref = form.get("order", "")
            return httpx.Response(
                200,
                json={"data": {ref: self.status_data.get(ref, {"status": "Pending"})}},
            )
        if action == "balance":
            return httpx.Response(200, json={"balance": self.balance, "currency": "USD"})
        if action == "refill":
            return httpx.Response(200, json={"refill": 1})
        if action == "cancel":
            return httpx.Response(200, json=[{"order": ref} for ref in form.get("orders", "").split(",")])
        return httpx.Response(200, json={})


def make_adapter(server: FakeSmmServer, *, code: str = "acme", key: str = SECRET) -> SmmV2Adapter:
    return SmmV2Adapter(
        provider_code=code,
        name="Acme panel",
        base_url="https://acme.example/api",
        api_key=key,
        timeout=2.0,
        transport=httpx.MockTransport(server.handler),
        host_guard=lambda _host: True,
    )


class StubAdapter(ProviderAdapter):
    def __init__(self, code: str, *, result: DeliveryResult | None = None,
                 error: Exception | None = None) -> None:
        self.code = code
        self.name = code
        self.result = result
        self.error = error
        self.calls = 0
        self.seen_service_ids: list[str | None] = []

    async def deliver(self, order, service) -> DeliveryResult:
        self.calls += 1
        self.seen_service_ids.append(service.provider_service_id)
        if self.error is not None:
            raise self.error
        assert self.result is not None
        return self.result

    async def services(self) -> list[dict]:
        return []

    async def balance(self) -> int:
        return 0


class ProviderTestBase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "provider.db"
        self.settings = Settings(
            database_path=self.db_path,
            embed_worker=False,
            allow_url_expansion=False,
            max_attempts=2,
            log_level="WARNING",
            provider_low_balance_cents=2000,
        )
        self.db = Database(self.db_path)
        await self.db.migrate()
        self.queue = QueueManager(self.db, self.settings)
        async with self.db.transaction() as conn:
            self.user_id = await create_user(
                conn, username="alice", email="alice@example.com", password_hash="x"
            )
        async with self.db.transaction() as conn:
            await wallet_apply(
                conn, self.user_id, 100_000, WalletKind.DEPOSIT, note="test funding"
            )

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self._tmp.cleanup()

    async def add_provider(self, *, code: str = "acme", markup_bps: int = 3000,
                           enabled: int = 1) -> None:
        await self.db.execute(
            "INSERT INTO providers (code, name, adapter, base_url, enabled,"
            " created_at, api_key_env, markup_bps) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (code, f"{code} provider", "smm_v2", "https://acme.example", enabled,
             iso(), "ACME_KEY", markup_bps),
        )

    def service(self, *, code: str = "acme_42", provider: str = "acme",
                price: int = 1000, cost: int = 100,
                provider_service_id: str | None = "42",
                fallback: str | None = None,
                fallback_service_id: str | None = None,
                min_quantity: int = 1) -> Service:
        return Service(
            code=code,
            platform=Platform.INSTAGRAM,
            target_kind=TargetKind.PROFILE,
            name="Instagram Followers",
            description="",
            min_quantity=min_quantity,
            max_quantity=100_000,
            price_per_1000_cents=price,
            provider_code=provider,
            cost_per_1000_cents=cost,
            provider_service_id=provider_service_id,
            fallback_provider_code=fallback,
            fallback_provider_service_id=fallback_service_id,
        )

    async def add_service_row(self, service: Service, *, enabled: int = 1) -> None:
        await self.db.execute(
            "INSERT INTO services (code, platform, target_kind, action, name,"
            " description, min_quantity, max_quantity, price_per_1000_cents,"
            " provider_code, enabled, created_at, public_id, cost_per_1000_cents,"
            " provider_service_id, fallback_provider_code, fallback_provider_service_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                service.code,
                service.platform.value,
                service.target_kind.value,
                "follow",
                service.name,
                service.description,
                service.min_quantity,
                service.max_quantity,
                service.price_per_1000_cents,
                service.provider_code,
                enabled,
                iso(),
                5000,
                service.cost_per_1000_cents,
                service.provider_service_id,
                service.fallback_provider_code,
                service.fallback_provider_service_id,
            ),
        )

    async def place_order(self, service: Service, *, quantity: int = 1000,
                          charge: int = 1000):
        target = ResolvedTarget(
            platform=Platform.INSTAGRAM,
            kind=TargetKind.PROFILE,
            platform_id="someone",
            canonical_url="https://www.instagram.com/someone/",
            raw_url="https://www.instagram.com/someone/",
            username="someone",
        )
        async with self.db.transaction() as conn:
            order, _ = await self.queue.enqueue_charged(
                conn,
                user_id=self.user_id,
                charge_cents=charge,
                cost_cents=service.cost_per_1000_cents,
                service=service,
                target=target,
                quantity=quantity,
            )
            if charge > 0:
                await wallet_apply(
                    conn, self.user_id, -charge, WalletKind.ORDER_CHARGE,
                    order_id=order.id, note="test order",
                )
        return order

    async def balance(self) -> int:
        row = await self.db.fetchone(
            "SELECT balance_cents FROM users WHERE id = ?", (self.user_id,)
        )
        return int(row["balance_cents"])

    async def order_row(self, order_id: int):
        row = await self.db.fetchone("SELECT * FROM orders WHERE id = ?", (order_id,))
        assert row is not None
        return row


class DeliveryAndPollTests(ProviderTestBase):
    async def test_add_moves_order_to_awaiting_with_provider_ref(self) -> None:
        server = FakeSmmServer()
        adapter = make_adapter(server)
        await self.add_provider()
        service = self.service()
        await self.add_service_row(service)
        order = await self.place_order(service)

        worker = WorkerPool(
            self.db, self.queue, AdapterRegistry([adapter]), self.settings, name="test"
        )
        self.assertEqual(await worker.drain(), 1)

        row = await self.order_row(order.id)
        self.assertEqual(row["status"], "awaiting")
        self.assertEqual(row["provider_ref"], "9001")
        add_request = [r for r in server.requests if r["action"] == "add"][-1]
        self.assertEqual(add_request["key"], SECRET)
        self.assertEqual(add_request["service"], "42")
        self.assertEqual(add_request["link"], "https://www.instagram.com/someone/")

    async def test_batch_status_completes_orders(self) -> None:
        server = FakeSmmServer()
        adapter = make_adapter(server)
        registry = AdapterRegistry([adapter])
        await self.add_provider()
        service = self.service()
        await self.add_service_row(service)

        server.add_response = {"order": 9001}
        first = await self.place_order(service)
        worker = WorkerPool(self.db, self.queue, registry, self.settings, name="test")
        await worker.drain()
        server.add_response = {"order": 9002}
        second = await self.place_order(service)
        await worker.drain()

        server.status_data = {
            "9001": {"status": "Completed", "remains": "0"},
            "9002": {"status": "Completed", "remains": "0"},
        }
        changed = await poll_open_orders(self.db, self.queue, registry)
        self.assertEqual(changed, 2)
        for order in (first, second):
            row = await self.order_row(order.id)
            self.assertEqual(row["status"], "completed")

        status_requests = [r for r in server.requests if r["action"] == "status"]
        self.assertEqual(len(status_requests), 1)
        sent = set(status_requests[0]["orders"].split(","))
        self.assertEqual(sent, {"9001", "9002"})

    async def test_partial_status_refunds_the_undelivered_part(self) -> None:
        server = FakeSmmServer()
        adapter = make_adapter(server)
        registry = AdapterRegistry([adapter])
        await self.add_provider()
        service = self.service()
        await self.add_service_row(service)
        order = await self.place_order(service, quantity=1000, charge=1000)

        worker = WorkerPool(self.db, self.queue, registry, self.settings, name="test")
        await worker.drain()
        server.status_data = {"9001": {"status": "Partial", "remains": "600"}}
        self.assertEqual(await poll_open_orders(self.db, self.queue, registry), 1)

        row = await self.order_row(order.id)
        self.assertEqual(row["status"], "partial")
        self.assertEqual(row["delivered_quantity"], 400)
        self.assertEqual(row["refunded_cents"], 600)
        self.assertEqual(await self.balance(), 99_600)

    async def test_cancelled_status_refunds_in_full(self) -> None:
        server = FakeSmmServer()
        adapter = make_adapter(server)
        registry = AdapterRegistry([adapter])
        await self.add_provider()
        service = self.service()
        await self.add_service_row(service)
        order = await self.place_order(service, quantity=1000, charge=1000)

        worker = WorkerPool(self.db, self.queue, registry, self.settings, name="test")
        await worker.drain()
        server.status_data = {"9001": {"status": "Canceled", "remains": "0"}}
        self.assertEqual(await poll_open_orders(self.db, self.queue, registry), 1)

        row = await self.order_row(order.id)
        self.assertEqual(row["status"], "cancelled")
        self.assertEqual(row["refunded_cents"], 1000)
        self.assertEqual(await self.balance(), 100_000)

    async def test_non_retryable_error_uses_fallback_provider(self) -> None:
        await self.add_provider(code="acme")
        await self.add_provider(code="backup")
        primary = StubAdapter(
            "acme", error=ProviderError("Incorrect service ID", retryable=False)
        )
        fallback = StubAdapter(
            "backup", result=DeliveryResult.ok("backup-1", deferred=True)
        )
        service = self.service(
            code="acme_42", provider="acme", fallback="backup",
            fallback_service_id="42-backup",
        )
        await self.add_service_row(service)
        order = await self.place_order(service, charge=1000)

        worker = WorkerPool(
            self.db, self.queue, AdapterRegistry([primary, fallback]),
            self.settings, name="test",
        )
        await worker.drain()

        row = await self.order_row(order.id)
        self.assertEqual(row["status"], "awaiting")
        self.assertEqual(row["provider_ref"], "backup-1")
        self.assertEqual(primary.calls, 1)
        self.assertEqual(fallback.calls, 1)
        self.assertEqual(fallback.seen_service_ids, ["42-backup"])

    async def test_non_retryable_error_without_fallback_fails_and_refunds(self) -> None:
        await self.add_provider(code="acme")
        primary = StubAdapter(
            "acme", error=ProviderError("Incorrect service ID", retryable=False)
        )
        service = self.service(code="acme_42", provider="acme")
        await self.add_service_row(service)
        order = await self.place_order(service, charge=1000)
        before = await self.balance()

        worker = WorkerPool(
            self.db, self.queue, AdapterRegistry([primary]), self.settings, name="test"
        )
        await worker.drain()

        row = await self.order_row(order.id)
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["refunded_cents"], 1000)
        self.assertEqual(await self.balance(), before + 1000)
        self.assertEqual(primary.calls, 1)


class CatalogSyncTests(ProviderTestBase):
    async def test_service_sync_creates_disabled_services_with_markup(self) -> None:
        server = FakeSmmServer()
        server.service_list = [
            {
                "service": 42,
                "name": "Instagram Followers",
                "category": "Instagram",
                "rate": "1.50",
                "min": "100",
                "max": "10000",
                "refill": True,
                "dripfeed": True,
                "cancel": True,
            }
        ]
        adapter = make_adapter(server)
        await self.add_provider(markup_bps=3000)

        summary = await sync_services(
            self.db, "acme", adapter, settings=self.settings
        )
        self.assertEqual(summary["created"], 1)
        self.assertEqual(summary["disabled"], 0)

        row = await self.db.fetchone(
            "SELECT * FROM services WHERE provider_code = ?"
            " AND provider_service_id = ?",
            ("acme", "42"),
        )
        assert row is not None
        self.assertEqual(row["enabled"], 0)  # admin must enable explicitly
        self.assertEqual(row["cost_per_1000_cents"], 150)
        self.assertEqual(row["price_per_1000_cents"], 195)  # ceil(150 * 1.30)
        self.assertIsNotNone(row["public_id"])
        self.assertEqual(row["refill_days"], 30)
        self.assertEqual(row["drip_feed_allowed"], 1)
        self.assertEqual(row["cancel_allowed"], 1)

        category = await self.db.fetchone(
            "SELECT * FROM categories WHERE platform = ? AND name = ?",
            ("instagram", "Instagram"),
        )
        self.assertIsNotNone(category)
        self.assertEqual(row["category_id"], category["id"])

        audit = await self.db.fetchone(
            "SELECT * FROM audit_log WHERE action = ? AND entity_id = ?",
            ("provider.services_sync", "acme"),
        )
        self.assertIsNotNone(audit)

    async def test_vanished_service_is_disabled_not_deleted(self) -> None:
        server = FakeSmmServer()
        server.service_list = [
            {"service": 42, "name": "Instagram Followers", "rate": "1.00"}
        ]
        adapter = make_adapter(server)
        await self.add_provider()
        await sync_services(self.db, "acme", adapter, settings=self.settings)

        server.service_list = [
            {"service": 43, "name": "Instagram Likes", "rate": "2.00"}
        ]
        summary = await sync_services(self.db, "acme", adapter, settings=self.settings)
        self.assertEqual(summary["created"], 1)
        self.assertEqual(summary["disabled"], 1)

        old = await self.db.fetchone(
            "SELECT * FROM services WHERE provider_code = ?"
            " AND provider_service_id = ?",
            ("acme", "42"),
        )
        assert old is not None
        self.assertEqual(old["enabled"], 0)
        count = await self.db.fetchone(
            "SELECT COUNT(*) AS n FROM services WHERE provider_code = ?", ("acme",)
        )
        self.assertEqual(count["n"], 2)  # disabled, never deleted

    async def test_check_balance_stores_value_and_warns_when_low(self) -> None:
        server = FakeSmmServer()
        server.balance = "50.00"
        adapter = make_adapter(server)
        await self.add_provider()

        balance = await check_balance(
            self.db, "acme", adapter, settings=self.settings
        )
        self.assertEqual(balance, 5000)
        row = await self.db.fetchone("SELECT * FROM providers WHERE code = ?", ("acme",))
        self.assertEqual(row["balance_cents"], 5000)
        self.assertIsNotNone(row["balance_checked_at"])

        server.balance = "10.00"  # 1000 cents is below the 2000 threshold
        with self.assertLogs("panel.provider_sync", level="WARNING"):
            await check_balance(self.db, "acme", adapter, settings=self.settings)

    async def test_provider_errors_never_leak_the_api_key(self) -> None:
        server = FakeSmmServer()
        server.error = "Incorrect service ID"
        adapter = make_adapter(server)

        with self.assertRaises(ProviderError) as caught:
            await adapter.services()
        self.assertNotIn(SECRET, str(caught.exception))

        await self.add_provider()
        server.service_list = [
            {"service": 42, "name": "Instagram Followers", "rate": "1.00"}
        ]
        server.error = None
        await sync_services(self.db, "acme", adapter, settings=self.settings)
        server.status_data = {"9001": {"status": "Some weird status"}}
        with self.assertLogs("panel.provider.smm_v2", level="WARNING") as captured:
            await adapter.status("9001")
        self.assertNotIn(SECRET, "\n".join(captured.output))

    def test_status_mapping_and_amount_conversion(self) -> None:
        self.assertEqual(map_status("Pending"), "awaiting")
        self.assertEqual(map_status("In Progress"), "awaiting")
        self.assertEqual(map_status("Processing"), "awaiting")
        self.assertEqual(map_status("Completed"), "completed")
        self.assertEqual(map_status("Partial"), "partial")
        self.assertEqual(map_status("Canceled"), "cancelled")
        self.assertIsNone(map_status("mystery"))
        self.assertEqual(amount_to_cents("1.50"), 150)
        self.assertEqual(amount_to_cents(2), 200)

    def test_base_url_must_be_public_https(self) -> None:
        with self.assertRaises(ValueError):
            SmmV2Adapter(
                base_url="http://acme.example", api_key=SECRET,
                host_guard=lambda _host: True,
            )
        with self.assertRaises(ValueError):
            SmmV2Adapter(
                base_url="https://localhost", api_key=SECRET,
                host_guard=lambda _host: False,
            )


class ProviderAdminApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "admin.db"
        settings = Settings(
            database_path=self.db_path,
            embed_worker=False,
            allow_url_expansion=False,
            log_level="WARNING",
        )
        self.app = create_app(settings)
        self.client = TestClient(self.app)
        self.client.__enter__()
        signup_admin(self.client, self.db_path)

        execute(
            self.db_path,
            "INSERT INTO providers (code, name, adapter, base_url, enabled,"
            " created_at, api_key_env, markup_bps) VALUES (?, ?, ?, ?, 1, ?, ?, ?)",
            ("acme", "Acme", "smm_v2", "https://acme.example", iso(), "ACME_KEY", 3000),
        )
        self.adapter = StubAdapter("acme")
        self.app.state.registry.register(self.adapter)

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self._tmp.cleanup()

    def test_admin_provider_endpoints(self) -> None:
        listed = self.client.get("/admin/providers")
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertIn("acme", [row["code"] for row in listed.json()])

        self.adapter.services = self._fake_services
        self.adapter.balance = self._fake_balance

        synced = self.client.post("/admin/providers/acme/sync-services")
        self.assertEqual(synced.status_code, 200, synced.text)
        self.assertEqual(synced.json()["created"], 1)

        checked = self.client.post("/admin/providers/acme/check-balance")
        self.assertEqual(checked.status_code, 200, checked.text)
        self.assertEqual(checked.json()["balance_cents"], 5000)

        polled = self.client.post("/admin/providers/poll-now")
        self.assertEqual(polled.status_code, 200, polled.text)
        self.assertEqual(polled.json(), {"updated": 0})

    async def _fake_services(self) -> list[dict]:
        return [{"service": 77, "name": "Instagram Likes", "rate": "1.00"}]

    async def _fake_balance(self) -> int:
        return 5000


class RegistryTests(unittest.TestCase):
    """``AdapterRegistry.from_settings`` reads the key from the named env var."""

    def test_registers_enabled_smm_v2_provider(self) -> None:
        asyncio.run(self._scenario(with_key=True))

    def test_skips_provider_when_env_key_is_missing(self) -> None:
        asyncio.run(self._scenario(with_key=False))

    async def _scenario(self, *, with_key: bool) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "registry.db")
            await db.migrate()
            try:
                await db.execute(
                    "INSERT INTO providers (code, name, adapter, base_url, enabled,"
                    " created_at, api_key_env, markup_bps)"
                    " VALUES (?, ?, ?, ?, 1, ?, ?, 3000)",
                    ("acme", "Acme", "smm_v2", "https://acme.example", iso(), "ACME_KEY"),
                )
                rows = await db.fetchall(
                    "SELECT * FROM providers WHERE enabled = 1"
                )
                settings = Settings(
                    database_path=Path(tmp) / "registry.db",
                    embed_worker=False,
                    allow_url_expansion=False,
                )
                env = {"ACME_KEY": SECRET} if with_key else {}
                with patch.dict(os.environ, env, clear=False), patch(
                    "app.providers.smm_v2.is_public_host", return_value=True
                ):
                    if with_key:
                        registry = AdapterRegistry.from_settings(settings, rows)
                    else:
                        with self.assertLogs("panel.providers", level="WARNING"):
                            registry = AdapterRegistry.from_settings(settings, rows)
                try:
                    if with_key:
                        self.assertIn("acme", registry.codes())
                    else:
                        self.assertNotIn("acme", registry.codes())
                finally:
                    await registry.aclose()
            finally:
                await db.close()


if __name__ == "__main__":
    unittest.main()
