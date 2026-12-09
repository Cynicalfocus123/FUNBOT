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

from .config import Settings
from .db import Database
from .models import (
    EventKind,
    Order,
    OrderStatus,
    ResolvedTarget,
    Service,
    TargetKind,
)
from .util import compute_backoff, dumps, iso, utc_now

log = logging.getLogger("panel.queue")

_ORDER_COLUMNS = (
    "id, public_id, platform, service_code, target_input, target_url, target_id,"
    " target_kind, quantity, status, priority, attempts, max_attempts,"
    " next_attempt_at, locked_by, lease_expires_at, provider_ref, last_error,"
    " external_ref, created_at, updated_at, completed_at"
)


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
                        target_id, target_kind, quantity, status, priority, attempts,
                        max_attempts, next_attempt_at, external_ref, idempotency_key,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?)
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
        self, order_id: int, *, provider_ref: str | None = None, note: str | None = None
    ) -> None:
        now = iso()
        async with self.db.transaction() as conn:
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
        log.info("order %s completed", order_id)

    async def mark_awaiting(
        self, order_id: int, *, provider_ref: str, note: str | None = None
    ) -> None:
        """Order left our hands and is waiting on an external provider."""
        async with self.db.transaction() as conn:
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

    async def fail(
        self, order_id: int, error: str, *, retryable: bool = True
    ) -> OrderStatus:
        """Record a failed attempt; schedule a retry or park the order."""
        now = utc_now()
        async with self.db.transaction() as conn:
            rows = await conn.execute_fetchall(
                "SELECT attempts, max_attempts FROM orders WHERE id = ?", (order_id,)
            )
            if not rows:
                raise KeyError(f"unknown order {order_id}")
            row = rows[0]
            attempts, max_attempts = int(row["attempts"]), int(row["max_attempts"])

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
            log.info(
                "order %s failed attempt %s/%s, retry in %.1fs",
                order_id, attempts, max_attempts, delay,
            )
            return status

    async def cancel(self, order_id: int, reason: str = "cancelled by operator") -> bool:
        async with self.db.transaction() as conn:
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
            return True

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
        if rows:
            log.warning("reaped %s expired lease(s)", len(rows))
        return len(rows)

    async def purge_terminal(self, older_than_days: int = 30) -> int:
        cutoff = iso(utc_now() - timedelta(days=older_than_days))
        async with self.db.transaction() as conn:
            cursor = await conn.execute(
                "DELETE FROM orders WHERE status IN (?, ?, ?, ?) AND updated_at < ?",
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

    # -- internals ---------------------------------------------------------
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
