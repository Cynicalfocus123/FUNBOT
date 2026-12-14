"""REST layer.

Order intake, status lookups, catalog browsing and operator actions. The app
factory is dependency-injectable, which is what the tests use to run against a
temporary database and an in-process worker pool.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, JSONResponse

from .admin.routes import router as admin_router
from .analytics.routes import router as analytics_router
from .apikeys.dashboard import router as api_dashboard_router
from .apikeys.reseller import router as api_v2_router
from .apikeys.routes import router as api_keys_router
from .auth.deps import get_current_user, get_optional_user, require_admin_access
from .auth.routes import router as auth_router
from .auth.throttle import LoginThrottle
from .config import Settings
from .db import Database
from .fulfilment import admin_router as fulfilment_admin_router
from .me import router as me_router
from .notify.routes import admin_router as notify_admin_router
from .notify.routes import router as notify_router
from .models import (
    OrderCreate,
    OrderStatus,
    OrderView,
    Role,
    Service,
    ServiceView,
    User,
)
from .orders_service import place_order
from .providers.registry import AdapterRegistry
from .pricing import quote
from .queue_manager import QueueManager
from .ratelimit import RateLimiter, client_ip
from .referrals.routes import admin_router as referrals_admin_router
from .referrals.routes import router as referrals_router
from .scheduler import build_scheduler
from .scheduler_routes import admin_router as scheduler_admin_router
from .tickets.routes import admin_router as tickets_admin_router
from .tickets.routes import router as tickets_router
from .urlresolver import UrlResolver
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
        scheduler = build_scheduler(db, queue, registry, settings)

        app.state.settings = settings
        app.state.db = db
        app.state.registry = registry
        app.state.queue = queue
        app.state.resolver = resolver
        app.state.worker = worker
        app.state.scheduler = scheduler
        app.state.login_throttle = LoginThrottle()

        if settings.embed_worker:
            await worker.start()
        if settings.run_scheduler:
            await scheduler.start()
        try:
            yield
        finally:
            await scheduler.stop()
            await worker.stop()
            await registry.aclose()
            await db.close()

    app = FastAPI(
        title="Social Media Service Panel",
        version="1.0.0",
        lifespan=lifespan,
    )
    #: Token buckets survive for the lifetime of the process (see app/ratelimit.py).
    app.state.ratelimit = RateLimiter()

    def _rate_scope(path: str) -> tuple[str, int] | None:
        """Which token bucket a path belongs to (``None`` = not limited here)."""
        if path == "/auth/me":
            # Every page load calls this; the strict bucket is for login/signup.
            return "public", settings.rate_public_per_min
        if path.startswith("/auth/"):
            return "auth", settings.rate_auth_per_min
        if path.startswith("/api/v2"):
            # The reseller API is limited per API key inside the endpoint, where
            # the key is known.
            return None
        if path in {"/healthz", "/services"} or path.startswith("/services/"):
            return "public", settings.rate_public_per_min
        if path.startswith("/orders/") and path.endswith("/events"):
            return "public", settings.rate_public_per_min
        if path.startswith("/tickets/attachments/"):
            return "public", settings.rate_public_per_min
        return None

    @app.middleware("http")
    async def rate_limit_middleware(request: Request, call_next):
        """Per-IP limits for the unauthenticated surface and ``/auth/*``."""
        scope = _rate_scope(request.url.path)
        if scope is not None:
            name, per_min = scope
            limiter: RateLimiter = request.app.state.ratelimit
            allowed, retry_after = limiter.hit(
                f"{name}:{client_ip(request, trust_proxy=settings.trust_proxy_headers)}",
                per_min=per_min,
            )
            if not allowed:
                return JSONResponse(
                    status_code=429,
                    content={"detail": "rate limit exceeded"},
                    headers={"Retry-After": str(retry_after)},
                )
        return await call_next(request)

    app.include_router(auth_router)
    app.include_router(me_router)
    app.include_router(api_keys_router)
    app.include_router(api_dashboard_router)
    app.include_router(tickets_router)
    app.include_router(notify_router)
    app.include_router(referrals_router)
    app.include_router(admin_router)
    app.include_router(analytics_router)
    app.include_router(tickets_admin_router)
    app.include_router(notify_admin_router)
    app.include_router(referrals_admin_router)
    app.include_router(scheduler_admin_router)
    # Admin-side control of the fulfilment worker pool (task 24).
    app.include_router(fulfilment_admin_router)
    app.include_router(api_v2_router)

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
        quantity: int = Query(default=1, ge=0),
        user: User | None = Depends(get_optional_user),
    ) -> dict[str, Any]:
        db: Database = request.app.state.db
        row = await db.get_service(code)
        if row is None:
            raise HTTPException(status_code=404, detail="unknown service_code")
        service = Service.from_row(row)
        if not service.enabled:
            raise HTTPException(status_code=409, detail="service is disabled")
        if quantity == 0:
            if not request.app.state.settings.test_mode:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"quantity must be between {service.min_quantity} "
                        f"and {service.max_quantity} for {service.code}"
                    ),
                )
        elif not service.min_quantity <= quantity <= service.max_quantity:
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
        order, created = await place_order(
            request, user, payload, idempotency_key=idempotency_key
        )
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

    # -- static front-end ---------------------------------------------------
    # Registered last so every API route keeps precedence. Only this explicit
    # allowlist is reachable: there is no StaticFiles mount, so .env, data/,
    # app/, tests/, prompts/ and mockups/ stay private.
    project_root = Path(__file__).resolve().parent.parent
    frontend_files = (
        "index.html",
        "service.html",
        "auth.html",
        "dashboard.html",
        "admin.html",
        "app.js",
        "admin.js",
        "data.js",
        "api.js",
    )

    def _frontend_route(file_name: str):
        async def _serve_frontend() -> FileResponse:
            path = project_root / file_name
            if not path.is_file():
                raise HTTPException(status_code=404, detail="not found")
            return FileResponse(path)

        return _serve_frontend

    @app.get("/", include_in_schema=False)
    async def serve_site_root() -> FileResponse:
        return FileResponse(project_root / "index.html")

    for _name in frontend_files:
        app.add_api_route(
            f"/{_name}",
            _frontend_route(_name),
            methods=["GET"],
            include_in_schema=False,
            name=f"frontend-{_name}",
        )

    return app


#: Module-level app for ``uvicorn app.api:app``.
app = create_app()
