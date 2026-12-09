"""Scheduler: intervals, isolation, cross-process locking and cleanup."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import create_app
from app.config import Settings
from app.db import Database
from app.queue_manager import QueueManager
from app.scheduler import (
    JobAlreadyRunning,
    ScheduledJob,
    Scheduler,
    cleanup_job,
    start_due_drip_runs,
    stuck_order_job,
)
from app.util import iso, utc_now
from tests.support import execute, signup_admin


class SchedulerCoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = Database(":memory:")
        self.addAsyncCleanup(self.db.close)
        await self.db.migrate()
        self.settings = Settings(scheduler_tick_seconds=0.01)

    def _scheduler(self, jobs: list[ScheduledJob]) -> Scheduler:
        return Scheduler(self.db, self.settings, jobs)

    async def _job_row(self, name: str):
        return await self.db.fetchone("SELECT * FROM job_runs WHERE name = ?", (name,))

    async def test_job_runs_at_its_interval(self) -> None:
        calls: list[datetime] = []

        async def job() -> dict[str, int]:
            calls.append(utc_now())
            return {"n": len(calls)}

        scheduler = self._scheduler([ScheduledJob("demo", 60, job)])
        start = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

        self.assertEqual(await scheduler.tick(now=start), ["demo"])
        self.assertEqual(
            await scheduler.tick(now=start + timedelta(seconds=30)), []
        )
        self.assertEqual(
            await scheduler.tick(now=start + timedelta(seconds=61)), ["demo"]
        )
        self.assertEqual(len(calls), 2)
        row = await self._job_row("demo")
        self.assertEqual(row["last_status"], "ok")
        self.assertIsNotNone(row["last_finished_at"])

    async def test_failing_job_does_not_stop_the_others(self) -> None:
        calls: list[str] = []

        async def failing() -> None:
            calls.append("failing")
            raise RuntimeError("boom")

        async def healthy() -> dict[str, bool]:
            calls.append("healthy")
            return {"ok": True}

        scheduler = self._scheduler(
            [ScheduledJob("failing", 60, failing), ScheduledJob("healthy", 60, healthy)]
        )
        start = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
        started = await scheduler.tick(now=start)

        self.assertIn("failing", started)
        self.assertIn("healthy", started)
        self.assertEqual(set(calls), {"failing", "healthy"})
        failing_row = await self._job_row("failing")
        self.assertEqual(failing_row["last_status"], "error")
        self.assertIn("boom", failing_row["last_error"])
        healthy_row = await self._job_row("healthy")
        self.assertEqual(healthy_row["last_status"], "ok")

    async def test_two_schedulers_on_one_database_run_a_job_once(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        path = Path(tmp.name) / "scheduler.db"
        first = Database(path)
        second = Database(path)
        try:
            await first.migrate()
            await second.connect()

            calls: list[str] = []

            async def job() -> None:
                calls.append("ran")

            settings = Settings(scheduler_tick_seconds=0.01)
            scheduler_a = Scheduler(
                first, settings, [ScheduledJob("shared", 60, job)]
            )
            scheduler_b = Scheduler(
                second, settings, [ScheduledJob("shared", 60, job)]
            )
            start = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
            await asyncio.gather(
                scheduler_a.tick(now=start), scheduler_b.tick(now=start)
            )
            self.assertEqual(calls, ["ran"])
        finally:
            await first.close()
            await second.close()
            tmp.cleanup()

    async def test_manual_run_is_rejected_while_already_running(self) -> None:
        running = asyncio.Event()
        release = asyncio.Event()

        async def slow() -> None:
            running.set()
            await release.wait()

        scheduler = self._scheduler([ScheduledJob("slow", 60, slow)])
        task = asyncio.create_task(scheduler.run_job("slow"))
        await asyncio.wait_for(running.wait(), timeout=5)
        try:
            with self.assertRaises(JobAlreadyRunning):
                await scheduler.run_job("slow", manual=True)
        finally:
            release.set()
            await asyncio.wait_for(task, timeout=5)


class SchedulerApiTests(unittest.TestCase):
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
        self.admin_token = signup_admin(
            self.client, self.db_path, username="admin"
        )["token"]

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self._tmp.cleanup()

    def _auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.admin_token}"}

    def test_jobs_listing_and_manual_run_conflict(self) -> None:
        # Pretend another process holds the lock: a manual run must answer 409.
        execute(
            self.db_path,
            "INSERT INTO job_runs (name, locked_by, locked_until, last_status)"
            " VALUES ('cleanup', 'other-process', ?, 'running')",
            (iso(utc_now() + timedelta(minutes=5)),),
        )
        conflict = self.client.post(
            "/admin/jobs/cleanup/run", headers=self._auth()
        )
        self.assertEqual(conflict.status_code, 409, conflict.text)

        missing = self.client.post("/admin/jobs/nope/run", headers=self._auth())
        self.assertEqual(missing.status_code, 404, missing.text)

        listing = self.client.get("/admin/jobs", headers=self._auth())
        self.assertEqual(listing.status_code, 200, listing.text)
        by_name = {row["name"]: row for row in listing.json()}
        self.assertIn("notification_sender", by_name)
        self.assertIn("poll_open_orders", by_name)
        self.assertTrue(by_name["cleanup"]["running"])
        self.assertEqual(by_name["cleanup"]["locked_by"], "other-process")


class MaintenanceJobTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = Database(":memory:")
        self.addAsyncCleanup(self.db.close)
        await self.db.migrate()
        self.settings = Settings()
        self.queue = QueueManager(self.db, self.settings)

    async def _user(self, username: str, *, role: str = "customer") -> int:
        return await self.db.execute(
            "INSERT INTO users (public_id, username, email, password_hash, role,"
            " created_at, updated_at) VALUES (?, ?, ?, 'hash', ?, ?, ?)",
            (f"u-{username}", username, f"{username}@example.com", role, iso(), iso()),
        )

    async def _order(
        self,
        *,
        user_id: int | None = None,
        status: str = "completed",
        updated_at: str | None = None,
        drip_runs: int | None = None,
        drip_interval_minutes: int | None = None,
        created_at: str | None = None,
        charge_cents: int = 0,
        refunded_cents: int = 0,
        quantity: int = 100,
    ) -> int:
        moment = updated_at or iso()
        return await self.db.execute(
            "INSERT INTO orders (public_id, platform, service_code, target_input,"
            " target_url, target_id, target_kind, quantity, user_id, charge_cents,"
            " refunded_cents, status, max_attempts, next_attempt_at, created_at,"
            " updated_at, drip_runs, drip_interval_minutes)"
            " VALUES (?, 'instagram', 'ig_followers', 'u',"
            " 'https://www.instagram.com/u/', 'u', 'profile', ?, ?, ?, ?, ?, 5, ?, ?, ?,"
            " ?, ?)",
            (
                uuid.uuid4().hex,
                quantity,
                user_id,
                charge_cents,
                refunded_cents,
                status,
                moment,
                created_at or moment,
                moment,
                drip_runs,
                drip_interval_minutes,
            ),
        )

    async def _count(self, table: str) -> int:
        row = await self.db.fetchone(f"SELECT COUNT(*) AS n FROM {table}")
        assert row is not None
        return int(row["n"])

    async def test_cleanup_deletes_only_old_rows(self) -> None:
        old = iso(utc_now() - timedelta(days=400))
        middle = iso(utc_now() - timedelta(days=100))
        recent = iso()
        user_id = await self._user("alice")
        admin_id = await self._user("admin", role="admin")

        old_order = await self._order(
            user_id=user_id, status="completed", updated_at=middle
        )
        await self._order(user_id=user_id, status="completed", updated_at=recent)
        # A completed order with commission history must never be purged.
        protected = await self._order(
            user_id=user_id, status="completed", updated_at=middle
        )
        await self.db.execute(
            "INSERT INTO referral_commissions (referrer_id, referred_user_id,"
            " order_id, amount_cents, status, available_at, created_at)"
            " VALUES (?, ?, ?, 10, 'paid', ?, ?)",
            (user_id, user_id, protected, recent, recent),
        )

        await self.db.execute(
            "INSERT INTO execution_log (at, level, source, message) VALUES (?, 'info', 't', 'old')",
            (old,),
        )
        await self.db.execute(
            "INSERT INTO execution_log (at, level, source, message) VALUES (?, 'info', 't', 'new')",
            (recent,),
        )
        await self.db.execute(
            "INSERT INTO audit_log (at, actor_label, action, entity_type, entity_id)"
            " VALUES (?, 'system', 'x', 'test', '1')",
            (old,),
        )
        await self.db.execute(
            "INSERT INTO audit_log (at, actor_label, action, entity_type, entity_id)"
            " VALUES (?, 'system', 'x', 'test', '2')",
            (recent,),
        )
        await self.db.execute(
            "INSERT INTO sessions (token_hash, user_id, created_at, expires_at)"
            " VALUES ('expired', ?, ?, ?)",
            (user_id, old, old),
        )
        await self.db.execute(
            "INSERT INTO sessions (token_hash, user_id, created_at, expires_at)"
            " VALUES ('fresh', ?, ?, ?)",
            (user_id, recent, iso(utc_now() + timedelta(days=1))),
        )
        for status, created, sent in (
            ("sent", old, old),
            ("sent", recent, recent),
            ("pending", old, None),
        ):
            await self.db.execute(
                "INSERT INTO notification_outbox (channel, user_id, event, target,"
                " payload_json, status, attempts, created_at, sent_at)"
                " VALUES ('email', ?, 'order.completed', 'a@example.com', '{}', ?, 1, ?, ?)",
                (admin_id, status, created, sent),
            )

        result = await cleanup_job(self.db, self.queue, self.settings)
        self.assertEqual(result["orders"], 0)  # orders are history: never purged daily
        self.assertEqual(await self._count("execution_log"), 1)
        self.assertEqual(await self._count("audit_log"), 1)
        self.assertEqual(await self._count("sessions"), 1)
        self.assertEqual(await self._count("notification_outbox"), 2)

        # Every order survives, including the old one.
        rows = await self.db.fetchall("SELECT id FROM orders ORDER BY id")
        self.assertEqual({int(row["id"]) for row in rows},
                         {old_order, old_order + 1, protected})
        self.assertIsNotNone(
            await self.db.fetchone("SELECT 1 FROM orders WHERE id = ?", (protected,))
        )

    async def test_stuck_order_is_flagged_once_without_refund(self) -> None:
        admin_id = await self._user("admin", role="admin")
        user_id = await self._user("alice")
        old = iso(utc_now() - timedelta(hours=50))
        order_id = await self._order(
            user_id=user_id,
            status="awaiting",
            updated_at=old,
            charge_cents=1000,
        )

        first = await stuck_order_job(self.db, self.settings)
        second = await stuck_order_job(self.db, self.settings)
        self.assertEqual(first["flagged"], 1)
        self.assertEqual(second["flagged"], 0)

        order = await self.db.fetchone("SELECT * FROM orders WHERE id = ?", (order_id,))
        self.assertEqual(order["status"], "awaiting")
        self.assertEqual(int(order["refunded_cents"]), 0)
        audit = await self.db.fetchone(
            "SELECT * FROM audit_log WHERE action = 'order.stuck' AND entity_id = ?",
            (order["public_id"],),
        )
        self.assertIsNotNone(audit)
        notification = await self.db.fetchone(
            "SELECT * FROM notification_outbox WHERE event = 'order.stuck'"
            " AND user_id = ?",
            (admin_id,),
        )
        self.assertIsNotNone(notification)

    async def test_drip_feed_backfills_and_starts_runs_once(self) -> None:
        created = iso(utc_now() - timedelta(minutes=25))
        order_id = await self._order(
            status="pending",
            created_at=created,
            updated_at=created,
            drip_runs=3,
            drip_interval_minutes=10,
            quantity=300,
        )
        first = await start_due_drip_runs(self.db)
        self.assertEqual(first["scheduled"], 3)
        self.assertEqual(first["started"], 3)
        second = await start_due_drip_runs(self.db)
        self.assertEqual(second["scheduled"], 0)
        self.assertEqual(second["started"], 0)

        runs = await self.db.fetchall(
            "SELECT * FROM drip_runs WHERE order_id = ? ORDER BY run_number",
            (order_id,),
        )
        self.assertEqual([int(row["quantity"]) for row in runs], [100, 100, 100])
        self.assertTrue(all(row["started_at"] is not None for row in runs))
        events = await self.db.fetchone(
            "SELECT COUNT(*) AS n FROM order_events WHERE order_id = ?"
            " AND kind = 'drip_run_started'",
            (order_id,),
        )
        self.assertEqual(int(events["n"]), 3)


if __name__ == "__main__":
    unittest.main()
