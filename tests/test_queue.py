"""Queue semantics: claim exclusivity, retry backoff, dead-letter, reaping."""

from __future__ import annotations

import unittest

from app.config import Settings
from app.db import Database
from app.models import OrderStatus, Platform, ResolvedTarget, Service, TargetKind
from app.queue_manager import QueueManager
from app.util import compute_backoff

_EPOCH_PAST = "2000-01-01T00:00:00+00:00"


def make_settings(**overrides) -> Settings:
    base = dict(
        database_path=":memory:",
        max_attempts=3,
        backoff_base_seconds=0.5,
        backoff_cap_seconds=1.0,
        claim_lease_seconds=60,
        poll_interval_seconds=0.01,
        allow_url_expansion=False,
    )
    base.update(overrides)
    return Settings(**base)


def make_service() -> Service:
    return Service(
        code="ig_followers",
        platform=Platform.INSTAGRAM,
        target_kind=TargetKind.PROFILE,
        name="Instagram Followers",
        description="",
        min_quantity=1,
        max_quantity=1000,
        price_per_1000_cents=100,
        provider_code="manual",
    )


def make_target() -> ResolvedTarget:
    return ResolvedTarget(
        platform=Platform.INSTAGRAM,
        kind=TargetKind.PROFILE,
        platform_id="someone",
        canonical_url="https://www.instagram.com/someone/",
        raw_url="https://www.instagram.com/someone/",
        username="someone",
    )


class QueueTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.settings = make_settings()
        self.db = Database(":memory:")
        await self.db.migrate()
        self.queue = QueueManager(self.db, self.settings)

    async def asyncTearDown(self) -> None:
        await self.db.close()

    async def _enqueue(self, **kwargs):
        return await self.queue.enqueue(
            service=make_service(), target=make_target(), quantity=10, **kwargs
        )

    async def _make_due(self, order_id: int) -> None:
        await self.db.execute(
            "UPDATE orders SET next_attempt_at = ? WHERE id = ?",
            (_EPOCH_PAST, order_id),
        )

    async def test_enqueue_and_claim_exclusivity(self) -> None:
        order, created = await self._enqueue()
        self.assertTrue(created)
        self.assertIs(order.status, OrderStatus.PENDING)
        self.assertEqual(order.attempts, 0)

        claimed = await self.queue.claim("worker-a", limit=1)
        self.assertEqual([o.id for o in claimed], [order.id])
        self.assertEqual(claimed[0].attempts, 1)
        self.assertIs(claimed[0].status, OrderStatus.IN_PROGRESS)

        # A second worker must not receive the same order.
        self.assertEqual(await self.queue.claim("worker-b", limit=5), [])

        await self.queue.complete(order.id, note="done")
        done = await self.queue.get(order.id)
        self.assertIs(done.status, OrderStatus.COMPLETED)
        self.assertIsNotNone(done.completed_at)

    async def test_idempotency_returns_existing_order(self) -> None:
        first, created_a = await self._enqueue(idempotency_key="abc")
        second, created_b = await self._enqueue(idempotency_key="abc")
        self.assertTrue(created_a)
        self.assertFalse(created_b)
        self.assertEqual(first.id, second.id)

    async def test_retry_then_dead_letter(self) -> None:
        order, _ = await self._enqueue()

        for attempt in (1, 2, 3):
            await self._make_due(order.id)
            claimed = await self.queue.claim(f"worker-{attempt}", limit=1)
            self.assertEqual(len(claimed), 1)
            status = await self.queue.fail(order.id, f"boom {attempt}")
            if attempt < 3:
                self.assertIs(status, OrderStatus.PENDING)
                fresh = await self.queue.get(order.id)
                self.assertGreater(fresh.next_attempt_at, _EPOCH_PAST)
            else:
                self.assertIs(status, OrderStatus.DEAD_LETTER)

        final = await self.queue.get(order.id)
        self.assertIs(final.status, OrderStatus.DEAD_LETTER)
        self.assertEqual(final.attempts, 3)
        self.assertIn("boom 3", final.last_error)

        events = await self.db.fetchall(
            "SELECT kind FROM order_events WHERE order_id = ? ORDER BY id", (order.id,)
        )
        kinds = [row["kind"] for row in events]
        self.assertIn("retry_scheduled", kinds)
        self.assertIn("failed", kinds)

    async def test_non_retryable_failure_is_terminal(self) -> None:
        order, _ = await self._enqueue()
        await self.queue.claim("worker-a")
        status = await self.queue.fail(order.id, "bad request", retryable=False)
        self.assertIs(status, OrderStatus.FAILED)
        fresh = await self.queue.get(order.id)
        self.assertIs(fresh.status, OrderStatus.FAILED)

    async def test_retry_timestamp_moves_into_the_future(self) -> None:
        order, _ = await self._enqueue()
        await self.queue.claim("w")
        before = await self.queue.get(order.id)
        await self.queue.fail(order.id, "x")
        after = await self.queue.get(order.id)
        self.assertGreater(after.next_attempt_at, before.next_attempt_at)
        self.assertIs(after.status, OrderStatus.PENDING)

    async def test_cancel_only_from_safe_states(self) -> None:
        order, _ = await self._enqueue()
        self.assertTrue(await self.queue.cancel(order.id))

        await self.queue.claim("worker-a")
        other, _ = await self._enqueue()
        await self.queue.claim("worker-b")
        self.assertFalse(await self.queue.cancel(other.id))

    async def test_lease_reaper_requeues(self) -> None:
        order, _ = await self._enqueue()
        await self.queue.claim("worker-a")
        await self.db.execute(
            "UPDATE orders SET lease_expires_at = ? WHERE id = ?",
            (_EPOCH_PAST, order.id),
        )
        self.assertEqual(await self.queue.reap_expired_leases(), 1)

        requeued = await self.queue.get(order.id)
        self.assertIs(requeued.status, OrderStatus.PENDING)
        self.assertIsNone(requeued.locked_by)

        await self._make_due(order.id)
        claimed = await self.queue.claim("worker-b")
        self.assertEqual(claimed[0].attempts, 2)

    async def test_stats_and_listing(self) -> None:
        order, _ = await self._enqueue()
        stats = await self.queue.stats()
        self.assertEqual(stats["orders"].get("pending"), 1)

        listed = await self.queue.list_orders(status=OrderStatus.PENDING)
        self.assertEqual([o.id for o in listed], [order.id])

    async def test_heartbeat_extends_only_owned_lease(self) -> None:
        order, _ = await self._enqueue()
        await self.queue.claim("worker-a")
        self.assertTrue(await self.queue.heartbeat(order.id, "worker-a"))
        self.assertFalse(await self.queue.heartbeat(order.id, "worker-b"))


class BackoffTests(unittest.TestCase):
    """Deterministic bounds for the jittered exponential schedule."""

    def test_bounds_and_cap(self) -> None:
        for attempt in range(1, 12):
            delay = compute_backoff(attempt, base=1.0, cap=8.0)
            ceiling = min(8.0, 2 ** (attempt - 1))
            self.assertGreaterEqual(delay, ceiling * 0.5)
            self.assertLessEqual(delay, ceiling)

    def test_zero_attempt_is_treated_as_first(self) -> None:
        self.assertGreaterEqual(compute_backoff(0, 1.0, 10.0), 0.5)
        self.assertLessEqual(compute_backoff(-5, 1.0, 10.0), 1.0)


if __name__ == "__main__":
    unittest.main()
