"""Customer order operations shared by every entry point.

``POST /orders`` and the reseller API's ``action=add`` both call
:func:`place_order`, so pricing, wallet charging, validation and idempotency can
never drift apart between the two front doors. ``POST /me/orders/{id}/refill``
and the reseller API's ``action=refill`` share :func:`request_refill` the same
way.

Both helpers raise ``HTTPException`` with the status codes the REST endpoints
document, so a caller that needs a different envelope (the reseller API answers
``200 {"error": ...}``) maps ``exc.detail`` to its own shape.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any

from fastapi import HTTPException, Request

from .db import Database
from .models import (
    Order,
    OrderCreate,
    OrderStatus,
    Service,
    User,
    WalletKind,
)
from .notify.outbox import maybe_balance_low
from .pricing import quote
from .queue_manager import QueueManager
from .urlresolver import UnresolvableTarget
from .util import iso, parse_iso, utc_now
from .wallet import InsufficientFunds, apply as wallet_apply


async def place_order(
    request: Request,
    user: User,
    payload: OrderCreate,
    *,
    idempotency_key: str | None = None,
    api_key_id: int | None = None,
) -> tuple[Order, bool]:
    """Validate, price, charge and enqueue one order.

    Returns ``(order, created)`` where ``created`` is ``False`` for an
    idempotent replay. Raises ``HTTPException``: 404 unknown service, 409
    disabled service / foreign idempotency key, 402 insufficient funds, 422 bad
    target, quantity or drip-feed geometry.

    ``api_key_id`` is only passed by the reseller API so the order remembers
    which customer key placed it; website orders leave it NULL.
    """
    db: Database = request.app.state.db
    queue: QueueManager = request.app.state.queue
    resolver = request.app.state.resolver
    settings = request.app.state.settings

    row = await db.get_service(payload.service_code)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown service_code")
    if not row["enabled"]:
        raise HTTPException(status_code=409, detail="service is disabled")
    service = Service.from_row(row)

    if payload.quantity == 0:
        if not settings.test_mode:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"quantity must be between {service.min_quantity} "
                    f"and {service.max_quantity} for {service.code}"
                ),
            )
    elif not service.min_quantity <= payload.quantity <= service.max_quantity:
        raise HTTPException(
            status_code=422,
            detail=(
                f"quantity must be between {service.min_quantity} "
                f"and {service.max_quantity} for {service.code}"
            ),
        )

    try:
        target = await resolver.resolve(payload.target)
    except UnresolvableTarget as exc:
        raise HTTPException(status_code=422, detail=f"invalid target: {exc}") from exc

    if target.kind is not service.target_kind:
        raise HTTPException(
            status_code=422,
            detail=(
                f"{service.code} expects a {service.target_kind.value} link, "
                f"got {target.kind.value}"
            ),
        )

    drip = payload.drip_feed
    drip_interval_minutes: int | None = None
    if drip is not None:
        if not service.drip_feed_allowed:
            raise HTTPException(
                status_code=422,
                detail=f"drip feed is not available for {service.code}",
            )
        if payload.quantity < service.min_quantity * drip.runs:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"drip feed needs at least {service.min_quantity} units per run "
                    f"({service.min_quantity * drip.runs} total for {drip.runs} runs)"
                ),
            )
        drip_interval_minutes = (
            drip.interval_minutes
            if drip.interval_minutes is not None
            else settings.drip_feed_default_minutes
        )

    rules = await db.list_price_rules()
    pricing = quote(service, payload.quantity, user.role, rules=rules)
    key = idempotency_key or payload.external_ref
    charge = pricing.charge_cents
    try:
        async with db.transaction() as conn:
            existing = None
            if key:
                async with conn.execute(
                    "SELECT * FROM orders WHERE idempotency_key = ?", (key,)
                ) as cur:
                    existing = await cur.fetchone()
            if existing is not None:
                if existing["user_id"] != user.id:
                    raise HTTPException(
                        status_code=409,
                        detail="idempotency key is already in use",
                    )
                order = Order.from_row(existing)
                created = False
            else:
                order, created = await queue.enqueue_charged(
                    conn,
                    user_id=user.id,
                    charge_cents=charge,
                    cost_cents=pricing.cost_cents,
                    service=service,
                    target=target,
                    quantity=payload.quantity,
                    external_ref=payload.external_ref,
                    idempotency_key=key,
                    drip_runs=drip.runs if drip is not None else None,
                    drip_interval_minutes=drip_interval_minutes,
                    api_key_id=api_key_id,
                )
                if charge > 0:
                    # Same transaction: a failed charge rolls the insert back.
                    balance_after = await wallet_apply(
                        conn,
                        user.id,
                        -charge,
                        WalletKind.ORDER_CHARGE,
                        order_id=order.id,
                        note=f"order charge: {service.code}",
                    )
                    # Same transaction as the debit, so a rollback drops the alert.
                    await maybe_balance_low(conn, user.id, balance_after, settings)
    except InsufficientFunds as exc:
        raise HTTPException(
            status_code=402,
            detail=(
                f"insufficient balance: {exc.balance_cents} cents available, "
                f"order costs {charge} cents"
            ),
        ) from exc
    return order, created


async def request_refill(
    queue: QueueManager, user_id: int, order_public_id: str
) -> tuple[Order, Any]:
    """Validate and queue a refill request for one of ``user_id``'s orders.

    Returns ``(order, refill_row)``. Raises ``HTTPException``: 404 for an order
    that is not the caller's, 409 when the order/service/window does not allow a
    refill or one is already pending.
    """
    db: Database = queue.db
    order = await queue.get_user_order(user_id, order_public_id)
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
                (order.id, user_id, "pending", iso()),
            )
            refill_id = cursor.lastrowid
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail="a refill request is already pending for this order",
        ) from exc

    row = await db.fetchone("SELECT * FROM refill_requests WHERE id = ?", (refill_id,))
    assert row is not None
    return order, row
