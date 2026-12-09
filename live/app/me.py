"""Customer self-service endpoints (``/me``): orders, wallet and deposits.

Every route requires a logged-in user and only ever exposes that user's own
rows; another customer's order is reported as 404, never 403.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from .auth.deps import get_current_user
from .db import Database
from .models import (
    DepositCreate,
    DepositView,
    OrderStatus,
    OrderView,
    OrdersPage,
    RefillView,
    User,
    WalletPage,
    WalletTransactionView,
)
from .queue_manager import QueueManager
from .util import iso, parse_iso, utc_now

router = APIRouter(prefix="/me", tags=["me"])


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


@router.get("/orders", response_model=OrdersPage)
async def my_orders(
    request: Request,
    order_status: str = Query(default="all", alias="status"),
    search: str | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(get_current_user),
) -> OrdersPage:
    """The caller's orders, filtered by UI tab and optional search term."""
    queue: QueueManager = request.app.state.queue
    try:
        orders = await queue.list_user_orders(
            user.id, tab=order_status, search=search, limit=limit, offset=offset
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    counts = await queue.user_order_counts(user.id)
    return OrdersPage(
        orders=[OrderView.from_order(order) for order in orders], counts=counts
    )


@router.get("/orders/{public_id}", response_model=OrderView)
async def my_order(
    public_id: str, request: Request, user: User = Depends(get_current_user)
) -> OrderView:
    queue: QueueManager = request.app.state.queue
    order = await queue.get_user_order(user.id, public_id)
    if order is None:
        raise HTTPException(status_code=404, detail="order not found")
    return OrderView.from_order(order)


@router.post("/orders/{public_id}/cancel", response_model=OrderView)
async def cancel_my_order(
    public_id: str, request: Request, user: User = Depends(get_current_user)
) -> OrderView:
    """Cancel a still-pending order and refund its full charge."""
    queue: QueueManager = request.app.state.queue
    order = await queue.get_user_order(user.id, public_id)
    if order is None:
        raise HTTPException(status_code=404, detail="order not found")
    if order.status is not OrderStatus.PENDING:
        raise HTTPException(
            status_code=409,
            detail=f"order in status {order.status.value} cannot be cancelled",
        )
    cancelled = await queue.cancel(
        order.id, reason="cancelled by customer", actor=user
    )
    if not cancelled:
        raise HTTPException(status_code=409, detail="order can no longer be cancelled")
    refreshed = await queue.get_user_order(user.id, public_id)
    assert refreshed is not None
    return OrderView.from_order(refreshed)


@router.post(
    "/orders/{public_id}/refill",
    response_model=RefillView,
    status_code=status.HTTP_201_CREATED,
)
async def request_refill(
    public_id: str, request: Request, user: User = Depends(get_current_user)
) -> RefillView:
    """Ask for a refill of a completed/partial order, if the service allows it."""
    db: Database = request.app.state.db
    queue: QueueManager = request.app.state.queue

    order = await queue.get_user_order(user.id, public_id)
    if order is None:
        raise HTTPException(status_code=404, detail="order not found")
    if order.status not in (OrderStatus.COMPLETED, OrderStatus.PARTIAL):
        raise HTTPException(
            status_code=409,
            detail=f"order in status {order.status.value} is not eligible for a refill",
        )
    if order.completed_at is None:
        raise HTTPException(status_code=409, detail="order has not completed yet")

    service_row = await db.get_service(order.service_code)
    if service_row is None:
        raise HTTPException(status_code=409, detail="service is no longer available")
    refill_days = int(service_row["refill_days"] or 0)
    if refill_days <= 0:
        raise HTTPException(
            status_code=409, detail="this service does not include a refill guarantee"
        )
    if utc_now() - parse_iso(order.completed_at) > timedelta(days=refill_days):
        raise HTTPException(
            status_code=409,
            detail=f"the {refill_days}-day refill window has passed",
        )

    try:
        async with db.transaction() as conn:
            cursor = await conn.execute(
                "INSERT INTO refill_requests (order_id, user_id, status, created_at)"
                " VALUES (?, ?, ?, ?)",
                (order.id, user.id, "pending", iso()),
            )
            refill_id = cursor.lastrowid
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail="a refill request is already pending for this order",
        ) from exc

    row = await db.fetchone(
        "SELECT * FROM refill_requests WHERE id = ?", (refill_id,)
    )
    assert row is not None
    return RefillView.from_row(row, order.public_id)


@router.get("/wallet", response_model=WalletPage)
async def my_wallet(
    request: Request, user: User = Depends(get_current_user)
) -> WalletPage:
    """Current balance plus the last 50 wallet journal rows."""
    db: Database = request.app.state.db
    balance_row = await db.fetchone(
        "SELECT balance_cents FROM users WHERE id = ?", (user.id,)
    )
    rows = await db.fetchall(
        "SELECT * FROM wallet_transactions WHERE user_id = ?"
        " ORDER BY id DESC LIMIT 50",
        (user.id,),
    )
    return WalletPage(
        balance_cents=int(balance_row["balance_cents"]) if balance_row else 0,
        transactions=[WalletTransactionView.from_row(row) for row in rows],
    )


@router.post(
    "/deposits", response_model=DepositView, status_code=status.HTTP_201_CREATED
)
async def create_deposit(
    payload: DepositCreate, request: Request, user: User = Depends(get_current_user)
) -> DepositView:
    """Queue a pending deposit request. It does not touch the balance."""
    db: Database = request.app.state.db
    settings = request.app.state.settings
    if payload.amount_cents < settings.min_deposit_cents:
        raise HTTPException(
            status_code=422,
            detail=f"minimum deposit is {settings.min_deposit_cents} cents",
        )
    async with db.transaction() as conn:
        cursor = await conn.execute(
            "INSERT INTO deposit_requests (user_id, amount_cents, method, reference,"
            " status, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                user.id,
                payload.amount_cents,
                payload.method,
                payload.reference,
                "pending",
                iso(),
            ),
        )
        deposit_id = cursor.lastrowid
    row = await db.fetchone("SELECT * FROM deposit_requests WHERE id = ?", (deposit_id,))
    assert row is not None
    return DepositView.from_row(row)


@router.get("/deposits", response_model=list[DepositView])
async def my_deposits(
    request: Request, user: User = Depends(get_current_user)
) -> list[DepositView]:
    db: Database = request.app.state.db
    rows = await db.fetchall(
        "SELECT * FROM deposit_requests WHERE user_id = ? ORDER BY id DESC",
        (user.id,),
    )
    return [DepositView.from_row(row) for row in rows]
