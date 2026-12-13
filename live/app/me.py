"""Customer self-service endpoints (``/me``): orders, wallet and deposits.

Every route requires a logged-in user and only ever exposes that user's own
rows; another customer's order is reported as 404, never 403.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from .auth.deps import get_current_user
from .db import Database
from .models import (
    DepositCreate,
    DepositView,
    OrderStatus,
    OrderView,
    OrdersPage,
    PaymentMethodKind,
    PaymentMethodView,
    RefillView,
    User,
    WalletPage,
    WalletTransactionView,
)
from .orders_service import request_refill as request_refill_order
from .queue_manager import QueueManager
from .util import iso

router = APIRouter(prefix="/me", tags=["me"])

#: Existing rows are numbered from 10001 by the migration, so a new request
#: takes the next free number above the current maximum.
_DEPOSIT_ID_BASE = 10000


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
    queue: QueueManager = request.app.state.queue
    order, row = await request_refill_order(queue, user.id, public_id)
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
    method_name = payload.method or ""
    if payload.method_code:
        method = await db.fetchone(
            "SELECT * FROM payment_methods WHERE code = ?", (payload.method_code,)
        )
        if method is None:
            raise HTTPException(status_code=422, detail="unknown payment method")
        if not int(method["enabled"]):
            raise HTTPException(
                status_code=422, detail="this payment method is not available"
            )
        if method["kind"] != PaymentMethodKind.MANUAL.value:
            raise HTTPException(
                status_code=422,
                detail="This payment method is not available yet",
            )
        if payload.amount_cents < int(method["min_cents"]):
            raise HTTPException(
                status_code=422,
                detail=(
                    f"minimum for {method['name']} is "
                    f"{int(method['min_cents'])} cents"
                ),
            )
        method_name = method["name"]
    async with db.transaction() as conn:
        async with conn.execute(
            "SELECT COALESCE(MAX(CAST(SUBSTR(public_id, 3) AS INTEGER)), ?) AS current"
            " FROM deposit_requests WHERE public_id LIKE 'F-%'",
            (_DEPOSIT_ID_BASE,),
        ) as cur:
            current = await cur.fetchone()
        public_id = f"F-{int(current['current'] or _DEPOSIT_ID_BASE) + 1}"
        cursor = await conn.execute(
            "INSERT INTO deposit_requests (user_id, amount_cents, method, method_code,"
            " public_id, reference, status, bonus_cents, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)",
            (
                user.id,
                payload.amount_cents,
                method_name,
                payload.method_code,
                public_id,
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


@router.get("/payment-methods", response_model=list[PaymentMethodView])
async def my_payment_methods(
    request: Request, user: User = Depends(get_current_user)
) -> list[PaymentMethodView]:
    """Enabled payment methods, in the order the operator arranged them."""
    db: Database = request.app.state.db
    rows = await db.fetchall(
        "SELECT * FROM payment_methods WHERE enabled = 1 ORDER BY sort_order, id"
    )
    return [PaymentMethodView.from_row(row) for row in rows]
