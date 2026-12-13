"""Small asyncio scheduler with a cross-process job lock.

Each job has a name, an interval and a lock. Two levels of locking exist:

* an ``asyncio.Lock`` per job, so the in-process loop and a manual admin run
  never overlap;
* the ``job_runs`` row, taken with ``BEGIN IMMEDIATE`` inside
  :meth:`Scheduler._try_start`, so two API/worker/scheduler processes sharing
  one SQLite database never run the same job at the same time.

A job that raises is logged, recorded as ``error`` in ``job_runs``, and does not
stop the loop or the other jobs.

``tick(now=...)`` is the testable heart: it starts every job whose interval has
elapsed. The loop started by :meth:`Scheduler.start` simply calls ``tick`` every
``SMM_SCHEDULER_TICK_SECONDS``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable

from .audit import record as audit_record
from .config import Settings
from .db import Database
from .models import EventKind, OrderStatus
from .notify.outbox import enqueue_order_stuck
from .notify.sender import run_once as run_notification_once
from .provider_sync import check_balance, poll_open_orders, sync_services
from .providers.base import ProviderError
from .providers.registry import AdapterRegistry, UnknownProvider
from .queue_manager import QueueManager
from .referrals import release_due_commissions
from .util import dumps, iso, parse_iso, utc_now

log = logging.getLogger("panel.scheduler")

#: Never let a crashed process hold a job lock for longer than this.
MAX_LOCK_SECONDS = 3600
#: Minimum lock lease, even for a 30-second interval.
MIN_LOCK_SECONDS = 60


@dataclass(frozen=True, slots=True)
class ScheduledJob:
    """One registered job: what to run and how often."""

    name: str
    interval_seconds: float
    run: Callable[[], Awaitable[Any]]
    lock_seconds: int | None = None

    @property
    def lease_seconds(self) -> int:
        if self.lock_seconds is not None:
            return max(1, int(self.lock_seconds))
        return min(max(int(self.interval_seconds), MIN_LOCK_SECONDS), MAX_LOCK_SECONDS)


class JobAlreadyRunning(Exception):
    """The job is already running (in this process or another one)."""

    def __init__(self, name: str) -> None:
        super().__init__(f"job {name!r} is already running")
        self.name = name


class UnknownJob(KeyError):
    """No job with that name is registered."""


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(item) for item in value]
    return str(value)


class Scheduler:
    """Runs registered jobs on their own intervals."""

    def __init__(
        self,
        db: Database,
        settings: Settings,
        jobs: list[ScheduledJob] | tuple[ScheduledJob, ...] = (),
    ) -> None:
        self.db = db
        self.settings = settings
        self._jobs: dict[str, ScheduledJob] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        for job in jobs:
            self.register(job)
        self._stopping = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._owner = (
            f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        )

    # -- registration ------------------------------------------------------
    def register(self, job: ScheduledJob) -> None:
        """Add one job; registering the same name twice is a programming error."""
        if job.name in self._jobs:
            raise ValueError(f"job already registered: {job.name}")
        self._jobs[job.name] = job
        self._locks[job.name] = asyncio.Lock()

    @property
    def jobs(self) -> list[ScheduledJob]:
        return list(self._jobs.values())

    def get(self, name: str) -> ScheduledJob:
        try:
            return self._jobs[name]
        except KeyError as exc:
            raise UnknownJob(name) from exc

    # -- lifecycle ---------------------------------------------------------
    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stopping.clear()
        self._task = asyncio.create_task(self._loop(), name="scheduler-loop")
        log.info(
            "scheduler started: %s job(s), owner=%s",
            len(self._jobs),
            self._owner,
        )

    async def stop(self) -> None:
        self._stopping.set()
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        log.info("scheduler stopped")

    async def run_forever(self) -> None:
        """Standalone entry point (``python -m app.run_scheduler``)."""
        await self.start()
        try:
            await self._stopping.wait()
        finally:
            await self.stop()

    async def _loop(self) -> None:
        # Wait one tick before the first pass: a short-lived API process (the
        # test client, a health check) must not kick off every job immediately.
        while not self._stopping.is_set():
            try:
                await asyncio.wait_for(
                    self._stopping.wait(),
                    timeout=self.settings.scheduler_tick_seconds,
                )
            except asyncio.TimeoutError:
                pass
            if self._stopping.is_set():
                break
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # pragma: no cover - tick already isolates jobs
                log.exception("scheduler tick failed")

    # -- one pass ----------------------------------------------------------
    async def tick(self, now: datetime | None = None) -> list[str]:
        """Run every job whose interval elapsed; returns the jobs started."""
        moment = now or utc_now()
        started: list[str] = []
        for job in self._jobs.values():
            if self._locks[job.name].locked():
                continue
            result = await self.run_job(job.name, manual=False, now=moment)
            if result.get("ran"):
                started.append(job.name)
        return started

    async def run_job(
        self,
        name: str,
        *,
        manual: bool = False,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Run one named job once, respecting both locks.

        Raises :class:`UnknownJob` for an unregistered name and
        :class:`JobAlreadyRunning` for a manual run while it is already running.
        """
        job = self.get(name)
        lock = self._locks[job.name]
        if lock.locked():
            if manual:
                raise JobAlreadyRunning(job.name)
            return {"ran": False, "job": job.name, "reason": "already running"}

        async with lock:
            moment = now or utc_now()
            started = await self._try_start(job, moment, manual=manual)
            if not started:
                if manual:
                    raise JobAlreadyRunning(job.name)
                return {"ran": False, "job": job.name, "reason": "locked or not due"}

            status = "ok"
            error: str | None = None
            result: Any = None
            try:
                result = await job.run()
            except asyncio.CancelledError:
                await self._finish(job, "cancelled", "cancelled", utc_now())
                raise
            except Exception as exc:  # noqa: BLE001 - isolate one bad job
                status = "error"
                error = f"{type(exc).__name__}: {exc}"[:1000]
                log.exception("job %s failed", job.name)
            await self._finish(job, status, error, utc_now())
            return {
                "ran": True,
                "job": job.name,
                "status": status,
                "error": error,
                "result": _jsonable(result),
            }

    # -- job_runs row lock -------------------------------------------------
    async def _try_start(
        self, job: ScheduledJob, moment: datetime, *, manual: bool
    ) -> bool:
        """Atomically take the job row lock; ``False`` when it is not ours."""
        now_text = iso(moment)
        locked_until = iso(moment + timedelta(seconds=job.lease_seconds))
        async with self.db.transaction() as conn:
            async with conn.execute(
                "SELECT name, locked_until, last_started_at FROM job_runs WHERE name = ?",
                (job.name,),
            ) as cur:
                row = await cur.fetchone()

            if row is None:
                await conn.execute(
                    "INSERT INTO job_runs (name, locked_by, locked_until,"
                    " last_started_at, last_status) VALUES (?, ?, ?, ?, 'running')",
                    (job.name, self._owner, locked_until, now_text),
                )
                return True

            if row["locked_until"] is not None and row["locked_until"] >= now_text:
                return False

            if not manual and row["last_started_at"] is not None:
                try:
                    last_started = parse_iso(row["last_started_at"])
                except (TypeError, ValueError):
                    last_started = None
                if last_started is not None and (
                    last_started + timedelta(seconds=job.interval_seconds) > moment
                ):
                    return False

            cursor = await conn.execute(
                "UPDATE job_runs SET locked_by = ?, locked_until = ?,"
                " last_started_at = ?, last_status = 'running', last_error = NULL"
                " WHERE name = ? AND (locked_until IS NULL OR locked_until < ?)",
                (self._owner, locked_until, now_text, job.name, now_text),
            )
            return (cursor.rowcount or 0) > 0

    async def _finish(
        self,
        job: ScheduledJob,
        status: str,
        error: str | None,
        moment: datetime,
    ) -> None:
        async with self.db.transaction() as conn:
            await conn.execute(
                "UPDATE job_runs SET locked_by = NULL, locked_until = NULL,"
                " last_finished_at = ?, last_status = ?, last_error = ?"
                " WHERE name = ? AND locked_by = ?",
                (iso(moment), status, error, job.name, self._owner),
            )


# --------------------------------------------------------------------------- #
# Job implementations
# --------------------------------------------------------------------------- #
async def provider_poll_job(
    db: Database, queue: QueueManager, registry: AdapterRegistry
) -> dict[str, int]:
    """Ask every provider about the orders it is still working on."""
    changed = await poll_open_orders(db, queue, registry)
    return {"updated": changed}


async def provider_balance_job(
    db: Database, registry: AdapterRegistry, settings: Settings
) -> dict[str, int]:
    """Refresh each provider's balance; low balances alert the admins."""
    rows = await db.fetchall("SELECT code FROM providers WHERE enabled = 1 ORDER BY code")
    checked = failed = 0
    for row in rows:
        code = str(row["code"])
        try:
            adapter = registry.get(code)
        except UnknownProvider:
            continue
        if getattr(adapter, "balance", None) is None:
            continue
        try:
            await check_balance(db, code, adapter, settings=settings)
            checked += 1
        except ProviderError as exc:
            failed += 1
            log.warning("provider %s balance check failed: %s", code, exc)
    return {"checked": checked, "failed": failed}


async def provider_sync_job(
    db: Database, registry: AdapterRegistry, settings: Settings
) -> dict[str, int]:
    """Import services/prices for every enabled provider that supports it."""
    rows = await db.fetchall("SELECT code FROM providers WHERE enabled = 1 ORDER BY code")
    synced = failed = 0
    for row in rows:
        code = str(row["code"])
        try:
            adapter = registry.get(code)
        except UnknownProvider:
            continue
        if getattr(adapter, "services", None) is None:
            continue
        try:
            await sync_services(db, code, adapter, settings=settings)
            synced += 1
        except ProviderError as exc:
            failed += 1
            log.warning("provider %s catalog sync failed: %s", code, exc)
    return {"synced": synced, "failed": failed}


async def notification_sender_job(
    db: Database, settings: Settings
) -> dict[str, int]:
    """Deliver due notification outbox rows."""
    return await run_notification_once(db=db, settings=settings, limit=50)


async def referral_release_job(db: Database) -> dict[str, int]:
    """Move held referral commissions past their hold into ``available``."""
    return {"released": await release_due_commissions(db)}


async def cleanup_job(
    db: Database, queue: QueueManager, settings: Settings
) -> dict[str, int]:
    """Daily retention: logs, audit, terminal orders, sessions, sent notices."""
    logs = await db.prune_logs(30)
    audit = await db.prune_audit(365)
    # Orders are customer history and financial records (wallet rows and
    # referral commissions point at them), so the daily job never deletes them.
    # ``queue.purge_terminal`` still exists for a deliberate manual cleanup.
    orders = 0
    cutoff = iso(utc_now() - timedelta(days=30))
    async with db.transaction() as conn:
        sessions = await conn.execute(
            "DELETE FROM sessions WHERE expires_at <= ?", (iso(),)
        )
        notifications = await conn.execute(
            "DELETE FROM notification_outbox WHERE status = 'sent'"
            " AND COALESCE(sent_at, created_at) < ?",
            (cutoff,),
        )
    return {
        "logs": logs,
        "audit": audit,
        "orders": orders,
        "sessions": sessions.rowcount or 0,
        "notifications": notifications.rowcount or 0,
    }


async def stuck_order_job(db: Database, settings: Settings) -> dict[str, int]:
    """Flag every ``awaiting`` order older than the threshold once. Never refund."""
    cutoff = iso(utc_now() - timedelta(hours=settings.stuck_awaiting_hours))
    rows = await db.fetchall(
        "SELECT id, public_id, updated_at FROM orders"
        " WHERE status = ? AND updated_at < ? ORDER BY id",
        (OrderStatus.AWAITING.value, cutoff),
    )
    flagged = 0
    for row in rows:
        exists = await db.fetchone(
            "SELECT 1 FROM audit_log WHERE action = 'order.stuck'"
            " AND entity_type = 'order' AND entity_id = ? LIMIT 1",
            (row["public_id"],),
        )
        if exists is not None:
            continue
        moment = utc_now()
        try:
            hours = max(
                0.0, (moment - parse_iso(row["updated_at"])).total_seconds() / 3600.0
            )
        except (TypeError, ValueError):
            hours = float(settings.stuck_awaiting_hours)
        async with db.transaction() as conn:
            await audit_record(
                conn,
                actor="system",
                action="order.stuck",
                entity_type="order",
                entity_id=row["public_id"],
                after={
                    "status": OrderStatus.AWAITING.value,
                    "hours_awaiting": round(hours, 1),
                    "threshold_hours": settings.stuck_awaiting_hours,
                    "auto_refunded": False,
                },
            )
            await enqueue_order_stuck(
                conn,
                order_public_id=row["public_id"],
                hours_awaiting=hours,
                status=OrderStatus.AWAITING.value,
            )
        flagged += 1
    return {"flagged": flagged}


async def start_due_drip_runs(
    db: Database, *, now: datetime | None = None, limit: int = 100
) -> dict[str, int]:
    """Materialise the drip schedule and start its next due run.

    An order carrying ``drip_runs`` metadata gets one ``drip_runs`` row per
    scheduled run (the quantity is split as evenly as possible). A run is
    "started" once its ``scheduled_at`` has passed: the job stamps
    ``started_at`` and writes a ``drip_run_started`` order event. Delivery itself
    still goes through the provider adapter (``smm_v2`` forwards runs/interval
    upstream; a manual provider sees the event as its work queue).
    """
    moment = now or utc_now()
    scheduled = 0
    started = 0
    async with db.transaction() as conn:
        async with conn.execute(
            "SELECT id, quantity, drip_runs, drip_interval_minutes, created_at"
            " FROM orders WHERE drip_runs IS NOT NULL AND drip_runs > 1"
            " AND NOT EXISTS (SELECT 1 FROM drip_runs d WHERE d.order_id = orders.id)"
            " ORDER BY id"
        ) as cur:
            orders = await cur.fetchall()
        for order in orders:
            runs = int(order["drip_runs"] or 0)
            if runs <= 1:
                continue
            interval = max(0, int(order["drip_interval_minutes"] or 0))
            base, remainder = divmod(int(order["quantity"]), runs)
            try:
                created_at = parse_iso(order["created_at"])
            except (TypeError, ValueError):
                created_at = moment
            for number in range(1, runs + 1):
                quantity = base + (1 if number <= remainder else 0)
                if quantity <= 0:
                    continue
                run_at = iso(created_at + timedelta(minutes=interval * (number - 1)))
                cursor = await conn.execute(
                    "INSERT OR IGNORE INTO drip_runs (order_id, run_number, quantity,"
                    " scheduled_at) VALUES (?, ?, ?, ?)",
                    (int(order["id"]), number, quantity, run_at),
                )
                scheduled += cursor.rowcount or 0

        async with conn.execute(
            "SELECT d.id, d.order_id, d.run_number, d.quantity, o.public_id"
            " FROM drip_runs d JOIN orders o ON o.id = d.order_id"
            " WHERE d.started_at IS NULL AND d.scheduled_at <= ?"
            " ORDER BY d.scheduled_at, d.id LIMIT ?",
            (iso(moment), max(1, int(limit))),
        ) as cur:
            due = await cur.fetchall()
        for run in due:
            cursor = await conn.execute(
                "UPDATE drip_runs SET started_at = ? WHERE id = ? AND started_at IS NULL",
                (iso(moment), int(run["id"])),
            )
            if (cursor.rowcount or 0) == 0:
                continue
            await conn.execute(
                "INSERT INTO order_events (order_id, at, kind, message, payload)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    int(run["order_id"]),
                    iso(moment),
                    EventKind.DRIP_RUN_STARTED.value,
                    f"drip run {run['run_number']} started ({run['quantity']} units)",
                    dumps(
                        {
                            "run_number": int(run["run_number"]),
                            "quantity": int(run["quantity"]),
                        }
                    ),
                ),
            )
            started += 1
    return {"scheduled": scheduled, "started": started}


async def drip_feed_job(db: Database, settings: Settings) -> dict[str, int]:
    return await start_due_drip_runs(db)


def build_scheduler(
    db: Database,
    queue: QueueManager,
    registry: AdapterRegistry,
    settings: Settings,
) -> Scheduler:
    """Register the built-in jobs with the intervals from configuration."""
    jobs = [
        ScheduledJob(
            "poll_open_orders",
            settings.provider_poll_interval_seconds,
            lambda: provider_poll_job(db, queue, registry),
        ),
        ScheduledJob(
            "provider_balance",
            settings.provider_balance_interval_seconds,
            lambda: provider_balance_job(db, registry, settings),
        ),
        ScheduledJob(
            "provider_sync",
            settings.provider_sync_interval_seconds,
            lambda: provider_sync_job(db, registry, settings),
        ),
        ScheduledJob(
            "notification_sender",
            settings.notification_send_interval_seconds,
            lambda: notification_sender_job(db, settings),
        ),
        ScheduledJob(
            "referral_release",
            settings.referral_release_interval_seconds,
            lambda: referral_release_job(db),
        ),
        ScheduledJob(
            "drip_feed",
            # The job only materialises/starts drip runs once per scan period;
            # the gap between individual runs comes from each order's own
            # ``drip_interval_minutes`` (see ``start_due_drip_runs``).
            settings.drip_feed_interval_seconds,
            lambda: drip_feed_job(db, settings),
        ),
        ScheduledJob(
            "cleanup",
            settings.cleanup_interval_seconds,
            lambda: cleanup_job(db, queue, settings),
        ),
        ScheduledJob(
            "stuck_orders",
            settings.stuck_order_interval_seconds,
            lambda: stuck_order_job(db, settings),
        ),
    ]
    return Scheduler(db, settings, jobs)
