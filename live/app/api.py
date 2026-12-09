"""REST layer.

Order intake, status lookups, catalog browsing and operator actions. The app
factory is dependency-injectable, which is what the tests use to run against a
temporary database and an in-process worker pool.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse

from .admin.routes import router as admin_router
from .auth.deps import get_current_user, get_optional_user, require_admin_access
from .auth.routes import router as auth_router
from .auth.throttle import LoginThrottle
from .config import Settings
from .db import Database
from .me import router as me_router
from .models import (
    Order,
    OrderCreate,
    OrderStatus,
    OrderView,
    ResolvedTarget,
    Role,
    Service,
    ServiceView,
    TargetKind,
    User,
    WalletKind,
)
from .providers.registry import AdapterRegistry
from .pricing import quote
from .queue_manager import QueueManager
from .tickets.routes import admin_router as tickets_admin_router
from .tickets.routes import router as tickets_router
from .urlresolver import UnresolvableTarget, UrlResolver
from .wallet import InsufficientFunds, apply as wallet_apply
from .worker import WorkerPool

log = logging.getLogger("panel.api")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the ASGI application."""

    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db = Database(settings.database_path)
        await db.migrate()
        provider_rows = await db.fetchall("SELECT * FROM providers WHERE enabled = 1")
        registry = AdapterRegistry.from_settings(settings, provider_rows)
        queue = QueueManager(db, settings)
        resolver = UrlResolver(settings)
        worker = WorkerPool(db, queue, registry, settings)

        app.state.settings = settings
        app.state.db = db
        app.state.registry = registry
        app.state.queue = queue
        app.state.resolver = resolver
        app.state.worker = worker
        app.state.login_throttle = LoginThrottle()

        if settings.embed_worker:
            await worker.start()
        try:
            yield
        finally:
            await worker.stop()
            await registry.aclose()
            await db.close()

    app = FastAPI(
        title="Social Media Service Panel",
        version="1.0.0",
        lifespan=lifespan,
    )

    app.include_router(auth_router)
    app.include_router(me_router)
    app.include_router(tickets_router)
    app.include_router(admin_router)
    app.include_router(tickets_admin_router)

    async def admin_guard(
        request: Request,
        x_admin_key: str | None = Header(default=None),
    ) -> None:
        """Allow either the legacy ``X-Admin-Key`` or an admin session."""
        if settings.admin_api_key and x_admin_key == settings.admin_api_key:
            return
        if settings.admin_api_key is None:
            # No key configured: keep the original open-operator behaviour.
            return
        user = await get_optional_user(request)
        if user is not None and user.role is Role.ADMIN:
            return
        raise HTTPException(status_code=401, detail="admin authentication required")

    # -- health ------------------------------------------------------------
    @app.get("/healthz")
    async def healthz(request: Request) -> dict[str, Any]:
        registry: AdapterRegistry = request.app.state.registry
        checks = {code: await registry.get(code).health() for code in registry.codes()}
        return {"status": "ok", "providers": checks}

    # -- catalog -----------------------------------------------------------
    def _service_payload(
        service: Service,
        category_name: str | None,
        price_per_1000_cents: int,
        *,
        include_cost: bool,
    ) -> dict[str, Any]:
        data: dict[str, Any] = {
            "public_id": service.public_id,
            "code": service.code,
            "name": service.name,
            "description": service.description,
            "platform": service.platform.value,
            "target_kind": service.target_kind.value,
            "category_name": category_name,
            "tier": service.tier,
            "price_per_1000_cents": price_per_1000_cents,
            "min_quantity": service.min_quantity,
            "max_quantity": service.max_quantity,
            "start_time_text": service.start_time_text,
            "avg_time_minutes": service.avg_time_minutes,
            "refill_days": service.refill_days,
            "drip_feed_allowed": service.drip_feed_allowed,
            "cancel_allowed": service.cancel_allowed,
            "tags": service.tags,
            "sort_order": service.sort_order,
        }
        if include_cost:
            data["cost_per_1000_cents"] = service.cost_per_1000_cents
        return data

    @app.get("/services")
    async def list_services(
        request: Request,
        platform: str | None = None,
        category_id: int | None = None,
        search: str | None = None,
        tag: str | None = None,
        user: User | None = Depends(get_optional_user),
    ) -> list[dict[str, Any]]:
        db: Database = request.app.state.db
        rows = await db.list_catalog(
            platform=platform,
            category_id=category_id,
            search=search,
            tag=tag,
        )
        rules = await db.list_price_rules()
        role = user.role if user is not None else Role.CUSTOMER
        is_admin = user is not None and user.role is Role.ADMIN
        payloads: list[dict[str, Any]] = []
        for row in rows:
            service = Service.from_row(row)
            price = quote(service, 1, role, rules=rules).unit_price_per_1000_cents
            payloads.append(
                _service_payload(
                    service,
                    row["category_name"],
                    price,
                    include_cost=is_admin,
                )
            )
        return payloads

    @app.get("/services/{code}/quote")
    async def quote_service(
        code: str,
        request: Request,
        quantity: int = Query(default=1, ge=1),
        user: User | None = Depends(get_optional_user),
    ) -> dict[str, Any]:
        db: Database = request.app.state.db
        row = await db.get_service(code)
        if row is None:
            raise HTTPException(status_code=404, detail="unknown service_code")
        service = Service.from_row(row)
        if not service.enabled:
            raise HTTPException(status_code=409, detail="service is disabled")
        if not service.min_quantity <= quantity <= service.max_quantity:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"quantity must be between {service.min_quantity} "
                    f"and {service.max_quantity} for {service.code}"
                ),
            )
        rules = await db.list_price_rules()
        role = user.role if user is not None else Role.CUSTOMER
        pricing = quote(service, quantity, role, rules=rules)
        payload: dict[str, Any] = {
            "service_code": service.code,
            "quantity": quantity,
            "unit_price_per_1000_cents": pricing.unit_price_per_1000_cents,
            "discount_bps": pricing.discount_bps,
            "charge_cents": pricing.charge_cents,
        }
        if user is not None and user.role is Role.ADMIN:
            payload["cost_cents"] = pricing.cost_cents
            payload["profit_cents"] = pricing.profit_cents
        return payload

    # -- intake ------------------------------------------------------------
    @app.post("/orders", response_model=OrderView, status_code=status.HTTP_202_ACCEPTED)
    async def create_order(
        payload: OrderCreate,
        request: Request,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        user: User = Depends(get_current_user),
    ) -> Any:
        db: Database = request.app.state.db
        queue: QueueManager = request.app.state.queue
        resolver: UrlResolver = request.app.state.resolver

        row = await db.get_service(payload.service_code)
        if row is None:
            raise HTTPException(status_code=404, detail="unknown service_code")
        if not row["enabled"]:
            raise HTTPException(status_code=409, detail="service is disabled")
        service = Service.from_row(row)

        if not service.min_quantity <= payload.quantity <= service.max_quantity:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"quantity must be between {service.min_quantity} "
                    f"and {service.max_quantity} for {service.code}"
                ),
            )

        try:
            target: ResolvedTarget = await resolver.resolve(payload.target)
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
                        drip_interval_minutes=(
                            drip.interval_minutes if drip is not None else None
                        ),
                    )
                    if charge > 0:
                        # Same transaction: a failed charge rolls the insert back.
                        await wallet_apply(
                            conn,
                            user.id,
                            -charge,
                            WalletKind.ORDER_CHARGE,
                            order_id=order.id,
                            note=f"order charge: {service.code}",
                        )
        except InsufficientFunds as exc:
            raise HTTPException(
                status_code=402,
                detail=(
                    f"insufficient balance: {exc.balance_cents} cents available, "
                    f"order costs {charge} cents"
                ),
            ) from exc

        view = OrderView.from_order(order)
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED if created else status.HTTP_200_OK,
            content=view.model_dump(),
        )

    # -- reads -------------------------------------------------------------
    @app.get(
        "/orders",
        response_model=list[OrderView],
        dependencies=[Depends(require_admin_access)],
    )
    async def list_orders(
        request: Request,
        order_status: OrderStatus | None = Query(default=None, alias="status"),
        platform: str | None = None,
        limit: int = Query(default=50, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ) -> list[OrderView]:
        orders = await request.app.state.queue.list_orders(
            status=order_status, platform=platform, limit=limit, offset=offset
        )
        return [OrderView.from_order(order) for order in orders]

    @app.get(
        "/orders/{public_id}",
        response_model=OrderView,
        dependencies=[Depends(require_admin_access)],
    )
    async def get_order(public_id: str, request: Request) -> OrderView:
        order = await request.app.state.queue.get_by_public_id(public_id)
        if order is None:
            raise HTTPException(status_code=404, detail="order not found")
        return OrderView.from_order(order)

    @app.get("/orders/{public_id}/events")
    async def get_order_events(public_id: str, request: Request) -> list[dict[str, Any]]:
        order = await request.app.state.queue.get_by_public_id(public_id)
        if order is None:
            raise HTTPException(status_code=404, detail="order not found")
        rows = await request.app.state.db.fetchall(
            "SELECT at, kind, message, payload FROM order_events"
            " WHERE order_id = ? ORDER BY id ASC",
            (order.id,),
        )
        return [dict(row) for row in rows]

    # -- operator actions --------------------------------------------------
    @app.post(
        "/orders/{public_id}/cancel",
        response_model=OrderView,
        dependencies=[Depends(admin_guard)],
    )
    async def cancel_order(public_id: str, request: Request) -> OrderView:
        queue: QueueManager = request.app.state.queue
        order = await queue.get_by_public_id(public_id)
        if order is None:
            raise HTTPException(status_code=404, detail="order not found")
        cancelled = await queue.cancel(order.id)
        if not cancelled:
            raise HTTPException(
                status_code=409, detail=f"order in status {order.status.value} cannot be cancelled"
            )
        refreshed = await queue.get_by_public_id(public_id)
        assert refreshed is not None
        return OrderView.from_order(refreshed)

    @app.post(
        "/orders/{public_id}/complete",
        response_model=OrderView,
        dependencies=[Depends(admin_guard)],
    )
    async def complete_order(
        public_id: str,
        request: Request,
        provider_ref: str | None = None,
    ) -> OrderView:
        queue: QueueManager = request.app.state.queue
        order = await queue.get_by_public_id(public_id)
        if order is None:
            raise HTTPException(status_code=404, detail="order not found")
        if order.status is not OrderStatus.AWAITING:
            raise HTTPException(
                status_code=409,
                detail=f"only awaiting orders can be completed (got {order.status.value})",
            )
        await queue.complete(
            order.id, provider_ref=provider_ref, note="confirmed by operator"
        )
        refreshed = await queue.get_by_public_id(public_id)
        assert refreshed is not None
        return OrderView.from_order(refreshed)

    @app.get("/stats")
    async def stats(request: Request) -> dict[str, Any]:
        return await request.app.state.queue.stats()

    return app


#: Module-level app for ``uvicorn app.api:app``.
app = create_app()
