"""Order queue.

The queue is the single source of truth for work in flight. Its contract:

* ``enqueue`` is idempotent on ``idempotency_key``.
* ``claim`` hands an order to exactly one worker (SQLite ``BEGIN IMMEDIATE`` +
  ``UPDATE ... RETURNING``), stamps a lease, and increments the attempt counter.
* ``fail`` schedules a jittered exponential retry, then parks the order in
  ``dead_letter`` once attempts are exhausted so a human can inspect it.
* A reaper returns orders whose worker died mid-flight to the queue.
"""

from __future__ import annotations

import logging
import sqlite3
import uuid
from datetime import timedelta
from typing import Any, Iterable, Sequence

from .audit import record as audit_record
from .config import Settings
from .db import Database
from .models import (
    EventKind,
    NotificationEvent,
    Order,
    OrderStatus,
    ResolvedTarget,
    Service,
    TargetKind,
    WalletKind,
)
from .notify.outbox import notify_order_event
from .referrals import create_commission_for_order, reverse_commission_for_refund
from .util import compute_backoff, dumps, iso, utc_now
from .wallet import apply as wallet_apply, ceil_div

log = logging.getLogger("panel.queue")

_ORDER_COLUMNS = (
    "id, public_id, platform, service_code, target_input, target_url, target_id,"
    " target_kind, quantity, user_id, charge_cents, refunded_cents, delivered_quantity,"
    " cost_cents, drip_runs, drip_interval_minutes,"
    " status, priority, attempts, max_attempts,"
    " next_attempt_at, locked_by, lease_expires_at, provider_ref, last_error,"
    " external_ref, created_at, updated_at, completed_at"
)

#: ``GET /me/orders`` tab -> stored status. ``all`` and ``refunds`` are virtual.
_USER_STATUS_TABS: dict[str, str] = {
    "pending": OrderStatus.PENDING.value,
    "in_progress": OrderStatus.IN_PROGRESS.value,
    "processing": OrderStatus.AWAITING.value,
    "completed": OrderStatus.COMPLETED.value,
    "partial": OrderStatus.PARTIAL.value,
    "cancelled": OrderStatus.CANCELLED.value,
}
_USER_TABS = frozenset({"all", "refunds", *_USER_STATUS_TABS})


class DuplicateOrder(Exception):
    """Raised when ``require_new`` is set and the idempotency key exists."""

    def __init__(self, order: Order) -> None:
        super().__init__(f"order already exists: {order.public_id}")
        self.order = order


class QueueManager:
    """Async façade over the ``orders`` table."""

    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    # -- ingest ------------------------------------------------------------
    async def enqueue(
        self,
        *,
        service: Service,
        target: ResolvedTarget,
        quantity: int,
        external_ref: str | None = None,
        idempotency_key: str | None = None,
        priority: int = 0,
        cost_cents: int = 0,
        drip_runs: int | None = None,
        drip_interval_minutes: int | None = None,
    ) -> tuple[Order, bool]:
        """Insert an order. Returns ``(order, created)``.

        When ``idempotency_key`` matches an existing row the existing order is
        returned unchanged, which makes the REST endpoint safe for client
        retries.
        """
        now = iso()
        public_id = uuid.uuid4().hex
        try:
            async with self.db.transaction() as conn:
                cursor = await conn.execute(
                    """
                    INSERT INTO orders (
                        public_id, platform, service_code, target_input, target_url,
                        target_id, target_kind, quantity, cost_cents, drip_runs,
                        drip_interval_minutes, status, priority, attempts,
                        max_attempts, next_attempt_at, external_ref, idempotency_key,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        public_id,
                        service.platform.value,
                        service.code,
                        target.raw_url or target.canonical_url,
                        target.canonical_url,
                        target.platform_id,
                        target.kind.value,
                        quantity,
                        int(cost_cents),
                        drip_runs,
                        drip_interval_minutes,
                        OrderStatus.PENDING.value,
                        int(priority),
                        self.settings.max_attempts,
                        now,
                        external_ref,
                        idempotency_key,
                        now,
                        now,
                    ),
                )
                order_id = cursor.lastrowid
                await self._event(
                    conn,
                    order_id,
                    EventKind.CREATED,
                    f"queued {quantity} x {service.code} for {target.platform.value}",
                    target.to_dict(),
                )
        except sqlite3.IntegrityError:
            existing = None
            if idempotency_key:
                existing = await self.db.fetchone(
                    f"SELECT {_ORDER_COLUMNS} FROM orders WHERE idempotency_key = ?",
                    (idempotency_key,),
                )
            if existing is None:
                raise
            return Order.from_row(existing), False

        row = await self.db.fetchone(
            f"SELECT {_ORDER_COLUMNS} FROM orders WHERE id = ?", (order_id,)
        )
        assert row is not None
        return Order.from_row(row), True

    async def enqueue_charged(
        self,
        conn: Any,
        *,
        user_id: int,
        charge_cents: int,
        service: Service,
        target: ResolvedTarget,
        quantity: int,
        external_ref: str | None = None,
        idempotency_key: str | None = None,
        priority: int = 0,
        cost_cents: int = 0,
        drip_runs: int | None = None,
        drip_interval_minutes: int | None = None,
        api_key_id: int | None = None,
    ) -> tuple[Order, bool]:
        """Insert an order owned by ``user_id`` inside the caller's transaction.

        The wallet debit happens in that same transaction, so a failed insert
        rolls the charge back. Idempotency is handled by the caller so a replay
        returns the original order without charging again. ``api_key_id`` is set
        only when the order came in through a customer API key (the reseller
        API); website orders keep NULL.
        """
        now = iso()
        public_id = uuid.uuid4().hex
        # Migration 1 declared ``quantity > 0``. A zero-quantity test order is
        # only reachable when SMM_TEST_MODE is on (place_order gates it), so
        # bypass that legacy CHECK for this one insert instead of rebuilding the
        # orders table. The pragma is connection-wide, so reset it immediately;
        # the caller's transaction already holds the write lock, no other write
        # can observe the relaxed setting.
        free_test = int(quantity) == 0
        if free_test:
            await conn.execute("PRAGMA ignore_check_constraints = ON")
        try:
            cursor = await conn.execute(
                """
                INSERT INTO orders (
                    public_id, platform, service_code, target_input, target_url,
                    target_id, target_kind, quantity, user_id, charge_cents, cost_cents,
                    drip_runs, drip_interval_minutes, status, priority, attempts,
                    max_attempts, next_attempt_at, external_ref, idempotency_key,
                    api_key_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    public_id,
                    service.platform.value,
                    service.code,
                    target.raw_url or target.canonical_url,
                    target.canonical_url,
                    target.platform_id,
                    target.kind.value,
                    quantity,
                    user_id,
                    int(charge_cents),
                    int(cost_cents),
                    drip_runs,
                    drip_interval_minutes,
                    OrderStatus.PENDING.value,
                    int(priority),
                    self.settings.max_attempts,
                    now,
                    external_ref,
                    idempotency_key,
                    api_key_id,
                    now,
                    now,
                ),
            )
        finally:
            if free_test:
                await conn.execute("PRAGMA ignore_check_constraints = OFF")
        order_id = cursor.lastrowid
        await self._event(
            conn,
            order_id,
            EventKind.CREATED,
            f"queued {quantity} x {service.code} for {target.platform.value}"
            f" (charged {int(charge_cents)} cents)",
            target.to_dict(),
        )
        async with conn.execute(
            f"SELECT {_ORDER_COLUMNS} FROM orders WHERE id = ?", (order_id,)
        ) as cur:
            row = await cur.fetchone()
        assert row is not None
        return Order.from_row(row), True

    # -- claim / lease -----------------------------------------------------
    async def claim(self, worker_id: str, limit: int = 1) -> list[Order]:
        """Atomically lease up to ``limit`` due orders to ``worker_id``."""
        if limit < 1:
            return []
        now = utc_now()
        lease_until = iso(now + timedelta(seconds=self.settings.claim_lease_seconds))
        async with self.db.transaction() as conn:
            cursor = await conn.execute(
                """
                UPDATE orders
                   SET status = ?, locked_by = ?, locked_at = ?, lease_expires_at = ?,
                       attempts = attempts + 1, updated_at = ?
                 WHERE id IN (
                       SELECT id FROM orders
                        WHERE status = ? AND next_attempt_at <= ?
                        ORDER BY priority DESC, id ASC
                        LIMIT ?
                 )
                RETURNING id
                """,
                (
                    OrderStatus.IN_PROGRESS.value,
                    worker_id,
                    iso(now),
                    lease_until,
                    iso(now),
                    OrderStatus.PENDING.value,
                    iso(now),
                    limit,
                ),
            )
            ids = [row["id"] for row in await cursor.fetchall()]
            if not ids:
                return []
            placeholders = ",".join("?" for _ in ids)
            rows = await conn.execute_fetchall(  # convenience: returns list[Row]
                f"SELECT {_ORDER_COLUMNS} FROM orders WHERE id IN ({placeholders})"
                " ORDER BY priority DESC, id ASC",
                ids,
            )
            orders = [Order.from_row(row) for row in rows]
            for order in orders:
                await self._event(
                    conn,
                    order.id,
                    EventKind.CLAIMED,
                    f"leased to {worker_id} (attempt {order.attempts}/{order.max_attempts})",
                )
                await self._audit_status(
                    conn,
                    order.id,
                    OrderStatus.PENDING.value,
                    OrderStatus.IN_PROGRESS.value,
                )

        if orders:
            log.info(
                "claimed orders %s for %s (attempts=%s)",
                [o.public_id for o in orders],
                worker_id,
                [o.attempts for o in orders],
            )
        return orders

    async def heartbeat(self, order_id: int, worker_id: str) -> bool:
        """Extend the lease of an in-flight order; ``False`` if it was lost."""
        lease_until = iso(
            utc_now() + timedelta(seconds=self.settings.claim_lease_seconds)
        )
        async with self.db.transaction() as conn:
            cursor = await conn.execute(
                "UPDATE orders SET lease_expires_at = ?, updated_at = ?"
                " WHERE id = ? AND status = ? AND locked_by = ?",
                (lease_until, iso(), order_id, OrderStatus.IN_PROGRESS.value, worker_id),
            )
            return (cursor.rowcount or 0) > 0

    # -- terminal / deferred transitions -----------------------------------
    async def complete(
        self,
        order_id: int,
        *,
        provider_ref: str | None = None,
        note: str | None = None,
        actor: Any = None,
    ) -> None:
        now = iso()
        async with self.db.transaction() as conn:
            async with conn.execute(
                "SELECT status FROM orders WHERE id = ?", (order_id,)
            ) as cur:
                current = await cur.fetchone()
            cursor = await conn.execute(
                """
                UPDATE orders
                   SET status = ?, provider_ref = COALESCE(?, provider_ref),
                       completed_at = ?, updated_at = ?, locked_by = NULL,
                       lease_expires_at = NULL, last_error = NULL
                 WHERE id = ? AND status IN (?, ?, ?)
                """,
                (
                    OrderStatus.COMPLETED.value,
                    provider_ref,
                    now,
                    now,
                    order_id,
                    OrderStatus.IN_PROGRESS.value,
                    OrderStatus.AWAITING.value,
                    OrderStatus.PENDING.value,
                ),
            )
            if (cursor.rowcount or 0) == 0:
                raise KeyError(f"order {order_id} is not completable")
            await self._event(conn, order_id, EventKind.COMPLETED, note or "completed")
            await self._audit_status(
                conn,
                order_id,
                current["status"] if current is not None else None,
                OrderStatus.COMPLETED.value,
                actor,
            )
            await notify_order_event(
                conn, order_id, NotificationEvent.ORDER_COMPLETED.value
            )
            # Same transaction: a rollback also drops the referral commission.
            await create_commission_for_order(conn, order_id, self.settings)
        log.info("order %s completed", order_id)

    async def mark_awaiting(
        self,
        order_id: int,
        *,
        provider_ref: str,
        note: str | None = None,
        actor: Any = None,
    ) -> None:
        """Order left our hands and is waiting on an external provider."""
        async with self.db.transaction() as conn:
            async with conn.execute(
                "SELECT status FROM orders WHERE id = ?", (order_id,)
            ) as cur:
                current = await cur.fetchone()
            await conn.execute(
                """
                UPDATE orders
                   SET status = ?, provider_ref = ?, locked_by = NULL,
                       lease_expires_at = NULL, updated_at = ?
                 WHERE id = ?
                """,
                (OrderStatus.AWAITING.value, provider_ref, iso(), order_id),
            )
            await self._event(
                conn, order_id, EventKind.PROVIDER_ACCEPTED,
                note or f"accepted by provider as {provider_ref}",
            )
            await self._audit_status(
                conn,
                order_id,
                current["status"] if current is not None else None,
                OrderStatus.AWAITING.value,
                actor,
            )

    async def fail(
        self, order_id: int, error: str, *, retryable: bool = True, actor: Any = None
    ) -> OrderStatus:
        """Record a failed attempt; schedule a retry or park the order."""
        now = utc_now()
        async with self.db.transaction() as conn:
            rows = await conn.execute_fetchall(
                "SELECT status, attempts, max_attempts FROM orders WHERE id = ?",
                (order_id,),
            )
            if not rows:
                raise KeyError(f"unknown order {order_id}")
            row = rows[0]
            attempts, max_attempts = int(row["attempts"]), int(row["max_attempts"])
            before_status = row["status"]

            if not retryable or attempts >= max_attempts:
                status = OrderStatus.DEAD_LETTER if retryable else OrderStatus.FAILED
                await conn.execute(
                    "UPDATE orders SET status = ?, last_error = ?, locked_by = NULL,"
                    " lease_expires_at = NULL, updated_at = ? WHERE id = ?",
                    (status.value, error[:2000], iso(now), order_id),
                )
                await self._event(
                    conn, order_id, EventKind.FAILED, error[:2000],
                    {"status": status.value, "attempts": attempts},
                )
                refunded = await self._refund(
                    conn, order_id, note=f"refund: order {status.value}"
                )
                await self._audit_status(
                    conn, order_id, before_status, status.value, actor
                )
                if refunded > 0:
                    await notify_order_event(
                        conn, order_id, NotificationEvent.ORDER_FAILED.value
                    )
                log.warning("order %s -> %s: %s", order_id, status.value, error[:300])
                return status

            delay = compute_backoff(
                attempts, self.settings.backoff_base_seconds, self.settings.backoff_cap_seconds
            )
            status = OrderStatus.PENDING
            await conn.execute(
                "UPDATE orders SET status = ?, last_error = ?, locked_by = NULL,"
                " lease_expires_at = NULL, next_attempt_at = ?, updated_at = ?"
                " WHERE id = ?",
                (
                    status.value,
                    error[:2000],
                    iso(now + timedelta(seconds=delay)),
                    iso(now),
                    order_id,
                ),
            )
            await self._event(
                conn, order_id, EventKind.RETRY_SCHEDULED,
                f"attempt {attempts} failed, retrying in {delay:.1f}s",
                {"error": error[:1000]},
            )
            await self._audit_status(
                conn, order_id, before_status, status.value, actor
            )
            log.info(
                "order %s failed attempt %s/%s, retry in %.1fs",
                order_id, attempts, max_attempts, delay,
            )
            return status

    async def requeue_failed(
        self,
        order_id: int,
        *,
        reason: str = "requeued by operator",
        actor: Any = None,
    ) -> bool:
        """Put a ``failed``/``dead_letter`` order back on the queue.

        No money moves: the original charge still stands because nothing was
        refunded. An order that *was* refunded is refused, otherwise the
        customer would receive a delivery they no longer paid for.
        """
        async with self.db.transaction() as conn:
            async with conn.execute(
                "SELECT status, refunded_cents FROM orders WHERE id = ?", (order_id,)
            ) as cur:
                row = await cur.fetchone()
            if row is None:
                return False
            if row["status"] not in (
                OrderStatus.FAILED.value,
                OrderStatus.DEAD_LETTER.value,
            ):
                return False
            if int(row["refunded_cents"]) > 0:
                return False
            now = iso()
            cursor = await conn.execute(
                """
                UPDATE orders
                   SET status = ?, attempts = 0, next_attempt_at = ?,
                       locked_by = NULL, locked_at = NULL, lease_expires_at = NULL,
                       last_error = NULL, updated_at = ?
                 WHERE id = ? AND status IN (?, ?) AND refunded_cents = 0
                """,
                (
                    OrderStatus.PENDING.value,
                    now,
                    now,
                    order_id,
                    OrderStatus.FAILED.value,
                    OrderStatus.DEAD_LETTER.value,
                ),
            )
            if (cursor.rowcount or 0) == 0:
                return False
            await self._event(conn, order_id, EventKind.RETRY_SCHEDULED, reason)
            await self._audit_status(
                conn, order_id, row["status"], OrderStatus.PENDING.value, actor
            )
        log.info("order %s requeued", order_id)
        return True

    async def cancel(
        self, order_id: int, reason: str = "cancelled by operator", *, actor: Any = None
    ) -> bool:
        async with self.db.transaction() as conn:
            async with conn.execute(
                "SELECT status FROM orders WHERE id = ?", (order_id,)
            ) as cur:
                current = await cur.fetchone()
            if current is None or current["status"] not in (
                OrderStatus.PENDING.value,
                OrderStatus.AWAITING.value,
            ):
                return False
            cursor = await conn.execute(
                "UPDATE orders SET status = ?, updated_at = ?, locked_by = NULL,"
                " lease_expires_at = NULL WHERE id = ? AND status IN (?, ?)",
                (
                    OrderStatus.CANCELLED.value, iso(), order_id,
                    OrderStatus.PENDING.value, OrderStatus.AWAITING.value,
                ),
            )
            if (cursor.rowcount or 0) == 0:
                return False
            await self._event(conn, order_id, EventKind.CANCELLED, reason)
            await self._refund(conn, order_id, note="refund: order cancelled")
            await self._audit_status(
                conn, order_id, current["status"], OrderStatus.CANCELLED.value, actor
            )
            await notify_order_event(
                conn, order_id, NotificationEvent.ORDER_CANCELLED.value
            )
            return True

    async def mark_partial(
        self, order_id: int, delivered_quantity: int, *, actor: Any = None
    ) -> None:
        """Mark an order partially delivered and refund the undelivered share.

        The customer pays ``ceil(charge * delivered / quantity)``; everything
        above that is refunded, minus anything already refunded. A refund can
        never make ``refunded_cents`` exceed ``charge_cents``.
        """
        async with self.db.transaction() as conn:
            async with conn.execute(
                "SELECT status, quantity, charge_cents, refunded_cents"
                " FROM orders WHERE id = ?",
                (order_id,),
            ) as cur:
                row = await cur.fetchone()
            if row is None:
                raise KeyError(f"unknown order {order_id}")

            quantity = int(row["quantity"])
            delivered = max(0, min(int(delivered_quantity), quantity))
            charge = int(row["charge_cents"])
            earned = ceil_div(charge * delivered, quantity) if quantity > 0 else 0
            target_refund = max(0, charge - earned)
            already_refunded = int(row["refunded_cents"])
            await self._refund(
                conn,
                order_id,
                amount_cents=target_refund - already_refunded,
                note="refund: partial delivery",
            )
            now = iso()
            await conn.execute(
                "UPDATE orders SET status = ?, delivered_quantity = ?,"
                " updated_at = ?, completed_at = COALESCE(completed_at, ?)"
                " WHERE id = ?",
                (OrderStatus.PARTIAL.value, delivered, now, now, order_id),
            )
            await self._event(
                conn,
                order_id,
                EventKind.PARTIAL,
                f"partial delivery: {delivered}/{quantity}",
                {"delivered_quantity": delivered, "status": OrderStatus.PARTIAL.value},
            )
            await self._audit_status(
                conn, order_id, row["status"], OrderStatus.PARTIAL.value, actor
            )
            await notify_order_event(
                conn, order_id, NotificationEvent.ORDER_PARTIAL.value
            )
            await create_commission_for_order(conn, order_id, self.settings)
        log.info("order %s partially delivered (%s/%s)", order_id, delivered, quantity)

    # -- maintenance -------------------------------------------------------
    async def reap_expired_leases(self, limit: int = 100) -> int:
        """Return orders with a dead worker back to the queue.

        Attempts are *not* incremented here: they were already counted when the
        order was claimed. An order that keeps losing its worker will therefore
        reach ``dead_letter`` via :meth:`fail` on the next attempt.
        """
        now = iso()
        async with self.db.transaction() as conn:
            rows = await conn.execute_fetchall(
                "SELECT id, attempts, max_attempts FROM orders"
                " WHERE status = ? AND lease_expires_at IS NOT NULL"
                " AND lease_expires_at < ? LIMIT ?",
                (OrderStatus.IN_PROGRESS.value, now, limit),
            )
            for row in rows:
                if int(row["attempts"]) >= int(row["max_attempts"]):
                    await conn.execute(
                        "UPDATE orders SET status = ?, updated_at = ?,"
                        " locked_by = NULL, lease_expires_at = NULL WHERE id = ?",
                        (OrderStatus.DEAD_LETTER.value, now, row["id"]),
                    )
                    await self._event(
                        conn, row["id"], EventKind.LEASE_EXPIRED,
                        "lease expired after final attempt", {"dead_letter": True},
                    )
                    refunded = await self._refund(
                        conn, row["id"], note="refund: order dead_letter"
                    )
                    await self._audit_status(
                        conn,
                        row["id"],
                        OrderStatus.IN_PROGRESS.value,
                        OrderStatus.DEAD_LETTER.value,
                    )
                    if refunded > 0:
                        await notify_order_event(
                            conn, row["id"], NotificationEvent.ORDER_FAILED.value
                        )
                else:
                    await conn.execute(
                        "UPDATE orders SET status = ?, updated_at = ?,"
                        " locked_by = NULL, lease_expires_at = NULL WHERE id = ?",
                        (OrderStatus.PENDING.value, now, row["id"]),
                    )
                    await self._event(
                        conn, row["id"], EventKind.LEASE_EXPIRED,
                        "lease expired; requeued", {"attempts": row["attempts"]},
                    )
                    await self._audit_status(
                        conn,
                        row["id"],
                        OrderStatus.IN_PROGRESS.value,
                        OrderStatus.PENDING.value,
                    )
        if rows:
            log.warning("reaped %s expired lease(s)", len(rows))
        return len(rows)

    async def purge_terminal(self, older_than_days: int = 30) -> int:
        cutoff = iso(utc_now() - timedelta(days=older_than_days))
        async with self.db.transaction() as conn:
            cursor = await conn.execute(
                "DELETE FROM orders WHERE status IN (?, ?, ?, ?) AND updated_at < ?"
                " AND NOT EXISTS (SELECT 1 FROM referral_commissions c"
                "  WHERE c.order_id = orders.id)",
                (
                    OrderStatus.COMPLETED.value,
                    OrderStatus.FAILED.value,
                    OrderStatus.CANCELLED.value,
                    OrderStatus.DEAD_LETTER.value,
                    cutoff,
                ),
            )
            return cursor.rowcount or 0

    # -- reads -------------------------------------------------------------
    async def get_by_public_id(self, public_id: str) -> Order | None:
        row = await self.db.fetchone(
            f"SELECT {_ORDER_COLUMNS} FROM orders WHERE public_id = ?", (public_id,)
        )
        return Order.from_row(row) if row else None

    async def get(self, order_id: int) -> Order | None:
        row = await self.db.fetchone(
            f"SELECT {_ORDER_COLUMNS} FROM orders WHERE id = ?", (order_id,)
        )
        return Order.from_row(row) if row else None

    async def list_orders(
        self,
        *,
        status: OrderStatus | None = None,
        platform: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Order]:
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        if platform is not None:
            clauses.append("platform = ?")
            params.append(platform)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        params.extend([max(1, min(limit, 500)), max(0, offset)])
        rows = await self.db.fetchall(
            f"SELECT {_ORDER_COLUMNS} FROM orders{where}"
            " ORDER BY id DESC LIMIT ? OFFSET ?",
            params,
        )
        return [Order.from_row(row) for row in rows]

    async def stats(self) -> dict[str, Any]:
        rows = await self.db.fetchall(
            "SELECT status, COUNT(*) AS n FROM orders GROUP BY status"
        )
        counts = {row["status"]: row["n"] for row in rows}
        oldest = await self.db.fetchone(
            "SELECT MIN(created_at) AS oldest FROM orders WHERE status = ?",
            (OrderStatus.PENDING.value,),
        )
        return {
            "orders": counts,
            "pending_since": oldest["oldest"] if oldest else None,
        }

    # -- customer reads ----------------------------------------------------
    async def list_user_orders(
        self,
        user_id: int,
        *,
        tab: str = "all",
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Order]:
        """Orders owned by ``user_id``, filtered by UI tab / free-text search."""
        clauses = ["o.user_id = ?"]
        params: list[Any] = [user_id]
        tab = (tab or "all").lower()
        if tab == "refunds":
            clauses.append("o.refunded_cents > 0")
        elif tab != "all":
            status_value = _USER_STATUS_TABS.get(tab)
            if status_value is None:
                raise ValueError(f"unknown order status tab: {tab}")
            clauses.append("o.status = ?")
            params.append(status_value)
        term = (search or "").strip()
        if term:
            like = f"%{term}%"
            clauses.append(
                "(o.public_id LIKE ? OR o.target_url LIKE ? OR s.name LIKE ?)"
            )
            params.extend([like, like, like])
        params.extend([max(1, min(limit, 500)), max(0, offset)])
        rows = await self.db.fetchall(
            "SELECT o.* FROM orders o LEFT JOIN services s ON s.code = o.service_code"
            f" WHERE {' AND '.join(clauses)} ORDER BY o.id DESC LIMIT ? OFFSET ?",
            params,
        )
        return [Order.from_row(row) for row in rows]

    async def user_order_counts(self, user_id: int) -> dict[str, int]:
        """One count per ``/me/orders`` tab for ``user_id``."""
        rows = await self.db.fetchall(
            "SELECT status, COUNT(*) AS n,"
            " SUM(CASE WHEN refunded_cents > 0 THEN 1 ELSE 0 END) AS refunded_n"
            " FROM orders WHERE user_id = ? GROUP BY status",
            (user_id,),
        )
        counts = {
            tab: 0
            for tab in (
                "all", "pending", "in_progress", "processing",
                "completed", "partial", "cancelled", "refunds",
            )
        }
        for row in rows:
            n = int(row["n"])
            counts["all"] += n
            status_value = row["status"]
            tab = (
                "processing"
                if status_value == OrderStatus.AWAITING.value
                else status_value
            )
            if tab in counts:
                counts[tab] += n
            counts["refunds"] += int(row["refunded_n"] or 0)
        return counts

    async def get_user_order(self, user_id: int, public_id: str) -> Order | None:
        row = await self.db.fetchone(
            f"SELECT {_ORDER_COLUMNS} FROM orders WHERE public_id = ? AND user_id = ?",
            (public_id, user_id),
        )
        return Order.from_row(row) if row else None

    # -- internals ---------------------------------------------------------
    async def _audit_status(
        self,
        conn: Any,
        order_id: int,
        before: str | None,
        after: str,
        actor: Any = None,
    ) -> None:
        """Write an ``order.status`` audit row for one transition."""
        async with conn.execute(
            "SELECT public_id FROM orders WHERE id = ?", (order_id,)
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            return
        await audit_record(
            conn,
            actor=actor,
            action="order.status",
            entity_type="order",
            entity_id=row["public_id"],
            before={"status": before} if before is not None else None,
            after={"status": after},
        )

    async def _refund(
        self,
        conn: Any,
        order_id: int,
        *,
        amount_cents: int | None = None,
        note: str = "refund",
    ) -> int:
        """Refund up to ``charge_cents - refunded_cents`` in the same transaction.

        ``refunded_cents`` can never exceed ``charge_cents``. Returns the amount
        actually refunded (0 for orders without an owner/charge or already
        fully refunded).
        """
        async with conn.execute(
            "SELECT user_id, charge_cents, refunded_cents FROM orders WHERE id = ?",
            (order_id,),
        ) as cur:
            row = await cur.fetchone()
        if row is None or row["user_id"] is None:
            return 0
        remaining = max(0, int(row["charge_cents"]) - int(row["refunded_cents"]))
        amount = (
            remaining
            if amount_cents is None
            else min(max(0, int(amount_cents)), remaining)
        )
        if amount <= 0:
            return 0
        await wallet_apply(
            conn,
            int(row["user_id"]),
            amount,
            WalletKind.REFUND,
            order_id=order_id,
            note=note,
        )
        await conn.execute(
            "UPDATE orders SET refunded_cents = refunded_cents + ? WHERE id = ?",
            (amount, order_id),
        )
        # A refund can reverse an already-earned commission in the same commit.
        await reverse_commission_for_refund(conn, order_id)
        return amount

    async def _event(
        self,
        conn: Any,
        order_id: int | None,
        kind: EventKind,
        message: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        await conn.execute(
            "INSERT INTO order_events (order_id, at, kind, message, payload)"
            " VALUES (?, ?, ?, ?, ?)",
            (order_id, iso(), kind.value, message[:1000], dumps(payload) if payload else None),
        )
