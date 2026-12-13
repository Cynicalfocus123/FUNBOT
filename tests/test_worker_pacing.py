"""Provider pacing: concurrent orders for one provider must not burst."""

from __future__ import annotations

import asyncio
import tempfile
import time
import unittest
from pathlib import Path

from app.auth.accounts import create_user
from app.config import Settings
from app.db import Database
from app.models import (
    Platform,
    ResolvedTarget,
    Service,
    TargetKind,
    WalletKind,
)
from app.providers.base import DeliveryResult, ProviderAdapter
from app.providers.registry import AdapterRegistry
from app.queue_manager import QueueManager
from app.wallet import apply as wallet_apply
from app.worker import WorkerPool

_PACE_SECONDS = 0.25


class TimedAdapter(ProviderAdapter):
    code = "manual"
    name = "Timed manual adapter"

    def __init__(self) -> None:
        self.seen_at: list[float] = []

    async def deliver(self, order, service) -> DeliveryResult:
        self.seen_at.append(time.monotonic())
        return DeliveryResult.ok(f"ref-{order.public_id[:8]}", deferred=True)


class ProviderPacingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        db_path = Path(self._tmp.name) / "pacing.db"
        self.settings = Settings(
            database_path=db_path,
            embed_worker=False,
            allow_url_expansion=False,
            log_level="WARNING",
            provider_pace_seconds=_PACE_SECONDS,
            provider_pace_jitter_seconds=0.0,
        )
        self.db = Database(db_path)
        await self.db.migrate()
        self.queue = QueueManager(self.db, self.settings)

        async with self.db.transaction() as conn:
            self.user_id = await create_user(
                conn,
                username="alice",
                email="alice@example.com",
                password_hash="x",
            )
        async with self.db.transaction() as conn:
            await wallet_apply(
                conn, self.user_id, 100_000, WalletKind.DEPOSIT, note="test funding"
            )

        row = await self.db.get_service("ig_followers")
        assert row is not None
        self.service = Service.from_row(row)

        target = ResolvedTarget(
            platform=Platform.INSTAGRAM,
            kind=TargetKind.PROFILE,
            platform_id="someone",
            canonical_url="https://www.instagram.com/someone/",
            raw_url="https://www.instagram.com/someone/",
            username="someone",
        )
        async with self.db.transaction() as conn:
            for _ in range(4):
                order, _ = await self.queue.enqueue_charged(
                    conn,
                    user_id=self.user_id,
                    charge_cents=1000,
                    cost_cents=0,
                    service=self.service,
                    target=target,
                    quantity=1000,
                )
                await wallet_apply(
                    conn,
                    self.user_id,
                    -1000,
                    WalletKind.ORDER_CHARGE,
                    order_id=order.id,
                    note="test order",
                )

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self._tmp.cleanup()

    async def test_four_concurrent_orders_for_one_provider_are_spaced(self) -> None:
        adapter = TimedAdapter()
        self.assertEqual(adapter.code, self.service.provider_code)
        worker = WorkerPool(
            self.db,
            self.queue,
            AdapterRegistry([adapter]),
            self.settings,
            name="pacing-test",
        )

        claimed = await self.queue.claim("pacing-test", limit=4)
        self.assertEqual(len(claimed), 4)
        await asyncio.gather(
            *(worker._process(order, "pacing-test") for order in claimed)
        )

        times = sorted(adapter.seen_at)
        self.assertEqual(len(times), 4)
        gaps = [later - earlier for earlier, later in zip(times, times[1:])]
        for gap in gaps:
            self.assertGreaterEqual(gap, _PACE_SECONDS * 0.8, gaps)
        self.assertGreaterEqual(times[-1] - times[0], 3 * _PACE_SECONDS * 0.8, gaps)


if __name__ == "__main__":
    unittest.main()
