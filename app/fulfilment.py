"""Admin-side control of the fulfilment worker pool (task 24).

Order execution normally runs inside the API process (``SMM_EMBED_WORKER=true``) or in
a separate process (``python -m app.run_worker``). This router gives the admin panel
the same levers: watch what the pool is doing, start and stop it from the UI, and push
pending orders that sit inside a backoff window to due-right-now instead of waiting for
the interval. Nothing here talks to a provider directly - the pool claims orders and each
provider adapter delivers them, exactly as the standalone worker does.

Endpoints (all admin-gated via ``require_admin_access``):

- ``GET  /admin/fulfilment/status``    - running flag, concurrency, adapters, queue counts
- ``POST /admin/fulfilment/start``     - start the pool (idempotent; restarts a stopped one)
- ``POST /admin/fulfilment/stop``      - stop the pool
- ``POST /admin/fulfilment/dispatch``  - make pending orders due now (optionally one order)

Mutating routes append one ``audit_log`` row each.
"""

from __future__ import annotations

import contextlib
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .audit import Actor, record as audit_record
from .auth.deps import require_admin_access
from .models import EventKind, OrderStatus, User
from .queue_manager import QueueManager
from .util import iso, utc_now
from .worker import WorkerPool

admin_router = APIRouter(
    prefix="/admin/fulfilment",
    tags=["admin"],
    dependencies=[Depends(require_admin_access)],
)


class DispatchRequest(BaseModel):
    """Body of ``POST /admin/fulfilment/dispatch``."""

    #: Kick exactly this order (it must be pending). Omit to kick a batch.
    order_public_id: str | None = None
    #: Batch size when no single order is named.
    limit: int = Field(default=50, ge=1, le=500)


def _actor(admin: User | None) -> Actor:
    """Audit actor for the endpoint: an admin user or the shared API key."""
    if isinstance(admin, User):
        return Actor(admin.id, admin.username)
    return Actor(None, "admin-key")


def _pool(request: Request) -> WorkerPool:
    pool = getattr(request.app.state, "worker", None)
    if pool is None:  # pragma: no cover - the lifespan always sets it
        raise HTTPException(
            status_code=503, detail="fulfilment worker pool is not available"
        )
    return pool


async def _audit(
    request: Request, admin: User | None, action: str, after: dict[str, Any] | None = None
) -> None:
    """Append one audit row for an operator control action.

    These rows are not paired with a data change, so the insert runs as a plain
    autocommitted statement instead of opening a write transaction: if a worker
    task is cancelled mid-``BEGIN`` by a concurrent stop, the shared connection
    can still carry that orphaned begin, and ``db.transaction()`` would fail on
    "already inside a transaction".

    The best-effort ``ROLLBACK`` discards such an orphaned transaction before
    writing. A cancelled claim or delivery is rolled back to its last safe
    point (leases get reaped later), which is correct; without it the audit row
    would land inside that zombie transaction and never commit, so a fresh DB
    connection would not see it (this made ``fulfilment.stop`` audits vanish at
    random).
    """
    db = request.app.state.db
    with contextlib.suppress(Exception):
        await db.conn.execute("ROLLBACK")
    await audit_record(
        db.conn,
        actor=_actor(admin),
        action=action,
        entity_type="fulfilment",
        entity_id="worker-pool",
        after=after,
    )


@admin_router.get("/status")
async def fulfilment_status(
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """What the pool is doing right now, plus the order queue counts."""
    pool = _pool(request)
    settings = request.app.state.settings
    return {
        "running": pool.is_running,
        "workers": settings.worker_concurrency,
        "adapters": sorted(pool.registry.codes()),
        "provider_pace_seconds": settings.provider_pace_seconds,
        "poll_interval_seconds": settings.poll_interval_seconds,
        "queue": await request.app.state.queue.stats(),
    }


@admin_router.post("/start")
async def fulfilment_start(
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Start the pool inside this process. Already running? Nothing changes."""
    pool = _pool(request)
    settings = request.app.state.settings
    was_running = pool.is_running
    await pool.start()
    running = pool.is_running
    await _audit(
        request, admin, "fulfilment.start", {"running": running, "was_running": was_running}
    )
    message = (
        "Fulfilment workers were already running."
        if was_running
        else f"Fulfilment started: {settings.worker_concurrency} worker(s) claiming orders."
    )
    return {"running": running, "message": message}


@admin_router.post("/stop")
async def fulfilment_stop(
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Stop the pool. Orders already claimed finish their current attempt; nothing is lost."""
    pool = _pool(request)
    await pool.stop()
    running = pool.is_running
    await _audit(request, admin, "fulfilment.stop", {"running": running})
    return {
        "running": running,
        "message": "Fulfilment workers stopped. Queued orders wait until it is started again.",
    }


@admin_router.post("/dispatch")
async def fulfilment_dispatch(
    payload: DispatchRequest,
    request: Request,
    admin: User | None = Depends(require_admin_access),
) -> dict[str, Any]:
    """Make pending orders due immediately instead of waiting out a backoff window.

    With ``order_public_id`` the single named order is kicked (404 unknown, 409 not
    pending). Without it, up to ``limit`` pending orders whose next attempt lies in the
    future are moved to now - orders that are already due need no kick and are not
    counted. Each kicked order gets a ``retry_scheduled`` event.
    """
    db = request.app.state.db
    queue: QueueManager = request.app.state.queue

    if payload.order_public_id:
        row = await db.fetchone(
            "SELECT id, public_id, status FROM orders WHERE public_id = ?",
            (payload.order_public_id,),
        )
        if row is None:
            raise HTTPException(status_code=404, detail="order not found")
        if str(row["status"]) != OrderStatus.PENDING.value:
            raise HTTPException(
                status_code=409,
                detail=f"only pending orders can be dispatched (got {row['status']})",
            )
        candidate_ids = [int(row["id"])]
    else:
        future = iso(utc_now())
        rows = await db.fetchall(
            "SELECT id FROM orders WHERE status = ? AND next_attempt_at > ?"
            " ORDER BY priority DESC, id ASC LIMIT ?",
            (OrderStatus.PENDING.value, future, payload.limit),
        )
        candidate_ids = [int(row["id"]) for row in rows]

    kicked: list[int] = []
    if candidate_ids:
        placeholders = ", ".join("?" for _ in candidate_ids)
        now = iso(utc_now())
        async with db.transaction() as conn:
            cursor = await conn.execute(
                "UPDATE orders SET next_attempt_at = ?, updated_at = ?"
                f" WHERE id IN ({placeholders}) AND status = ? RETURNING id",
                (now, now, *candidate_ids, OrderStatus.PENDING.value),
            )
            ids = [int(item["id"]) for item in await cursor.fetchall()]
            label = _actor(admin).label if isinstance(admin, User) else "admin-key"
            for order_id in ids:
                await queue._event(
                    conn,
                    order_id,
                    EventKind.RETRY_SCHEDULED,
                    f"made due now by {label}",
                )
            kicked = ids

    public_ids: list[str] = []
    if kicked:
        rows = await db.fetchall(
            "SELECT public_id FROM orders WHERE id IN ("
            + ", ".join("?" for _ in kicked)
            + ")",
            tuple(kicked),
        )
        public_ids = [str(row["public_id"]) for row in rows]
    await _audit(
        request,
        admin,
        "fulfilment.dispatch",
        {"kicked": len(kicked), "order_public_ids": public_ids},
    )
    return {"kicked": len(kicked), "order_public_ids": public_ids}
