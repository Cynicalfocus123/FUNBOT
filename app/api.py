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

from .auth.deps import get_optional_user
from .auth.routes import router as auth_router
from .auth.throttle import LoginThrottle
from .config import Settings
from .db import Database
from .models import (
    OrderCreate,
    OrderStatus,
    OrderView,
    ResolvedTarget,
    Role,
    Service,
    ServiceView,
    TargetKind,
)
from .providers.registry import AdapterRegistry
from .queue_manager import QueueManager
from .urlresolver import UnresolvableTarget, UrlResolver
from .worker import WorkerPool

log = logging.getLogger("panel.api")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the ASGI application."""

    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db = Database(settings.database_path)
        await db.migrate()
        registry = AdapterRegistry.from_settings(settings)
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
    @app.get("/services", response_model=list[ServiceView])
    async def list_services(request: Request) -> list[ServiceView]:
        rows = await request.app.state.db.list_services()
        return [ServiceView.from_service(Service.from_row(row)) for row in rows]

    # -- intake ------------------------------------------------------------
    @app.post("/orders", response_model=OrderView, status_code=status.HTTP_202_ACCEPTED)
    async def create_order(
        payload: OrderCreate,
        request: Request,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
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

        order, created = await queue.enqueue(
            service=service,
            target=target,
            quantity=payload.quantity,
            external_ref=payload.external_ref,
            idempotency_key=idempotency_key or payload.external_ref,
        )
        view = OrderView.from_order(order)
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED if created else status.HTTP_200_OK,
            content=view.model_dump(),
        )

    # -- reads -------------------------------------------------------------
    @app.get("/orders", response_model=list[OrderView])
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

    @app.get("/orders/{public_id}", response_model=OrderView)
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
