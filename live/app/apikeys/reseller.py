"""Reseller API: ``POST /api/v2`` in the classic SMM-panel shape.

Third-party panel software expects ``200 OK`` with a JSON body for everything,
including failures (``{"error": "..."}``), which is why this module never raises
an error response except when a rate limit is hit.

``action=add`` and ``action=refill`` call :mod:`app.orders_service`, the exact
same code path as ``POST /orders`` and ``POST /me/orders/{id}/refill``, so
pricing, wallet charging and validation cannot diverge between the two front
doors. Everything a key can reach is scoped to the key owner's own orders.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from ..db import Database
from ..models import (
    DripFeed,
    OrderCreate,
    OrderStatus,
    Service,
    User,
    UserStatus,
)
from ..orders_service import place_order, request_refill
from ..pricing import quote
from ..ratelimit import client_ip
from ..util import cents_to_decimal
from .keys import find_active, touch

router = APIRouter(prefix="/api", tags=["api"])

#: The panel bills in one currency; the reseller API only reports it.
CURRENCY = "USD"
#: Upper bound on a batch ``status``/``cancel`` request.
MAX_BATCH_ORDERS = 100

#: Our internal status -> the wording panel software expects.
_STANDARD_STATUS: dict[str, str] = {
    OrderStatus.PENDING.value: "Pending",
    OrderStatus.IN_PROGRESS.value: "In progress",
    OrderStatus.AWAITING.value: "Processing",
    OrderStatus.COMPLETED.value: "Completed",
    OrderStatus.PARTIAL.value: "Partial",
    OrderStatus.REFUNDED.value: "Refunded",
    OrderStatus.FAILED.value: "Failed",
    OrderStatus.CANCELLED.value: "Canceled",
    OrderStatus.DEAD_LETTER.value: "Failed",
}


def _ok(content: Any) -> JSONResponse:
    """Every non-rate-limited answer is ``200`` (the standard expects that)."""
    return JSONResponse(status_code=200, content=content)


def _error(message: str) -> dict[str, str]:
    return {"error": message}


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _int(value: Any) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


async def _request_params(request: Request) -> dict[str, Any]:
    """Accept both ``application/json`` and form-encoded bodies."""
    content_type = request.headers.get("content-type", "")
    if "application/json" in content_type:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 - a broken body is a client error, not a crash
            return {}
        return body if isinstance(body, dict) else {}
    try:
        form = await request.form()
    except Exception:  # noqa: BLE001 - unparsable multipart/form body
        return {}
    return {key: form[key] for key in form}


async def _service_row(db: Database, reference: str) -> Any:
    """Resolve a service by its customer-facing number (or its code)."""
    row = None
    if reference.isdigit():
        row = await db.fetchone(
            "SELECT * FROM services WHERE public_id = ?", (int(reference),)
        )
    if row is None:
        row = await db.get_service(reference)
    return row


async def _services(
    request: Request,
    db: Database,
    user: User,
    params: dict[str, Any],
    api_key_id: int | None,
) -> list[dict[str, Any]]:
    """The enabled catalog priced for the key owner's role."""
    rows = await db.list_catalog()
    rules = await db.list_price_rules()
    catalogue: list[dict[str, Any]] = []
    for row in rows:
        service = Service.from_row(row)
        rate = quote(service, 1, user.role, rules=rules).unit_price_per_1000_cents
        catalogue.append(
            {
                "service": service.public_id,
                "name": service.name,
                "type": "Default",
                "category": row["category_name"] or "",
                "rate": cents_to_decimal(rate),
                "min": service.min_quantity,
                "max": service.max_quantity,
                "refill": service.refill_days > 0,
                "cancel": service.cancel_allowed,
                "dripfeed": service.drip_feed_allowed,
            }
        )
    return catalogue


async def _add(
    request: Request,
    db: Database,
    user: User,
    params: dict[str, Any],
    api_key_id: int | None,
) -> dict[str, Any]:
    """Queue an order through the shared POST /orders code path."""
    reference = _text(params.get("service"))
    link = _text(params.get("link"))
    quantity = _int(params.get("quantity"))
    if not reference:
        raise HTTPException(status_code=422, detail="service is required")
    if not link:
        raise HTTPException(status_code=422, detail="link is required")
    if quantity is None or quantity < 1:
        raise HTTPException(
            status_code=422, detail="quantity must be a positive integer"
        )

    row = await _service_row(db, reference)
    if row is None:
        raise HTTPException(status_code=404, detail="incorrect service id")

    drip: DripFeed | None = None
    runs_raw = _text(params.get("runs"))
    interval_raw = _text(params.get("interval"))
    if runs_raw or interval_raw:
        runs = _int(runs_raw)
        interval = _int(interval_raw)
        if runs is None or interval is None:
            raise HTTPException(
                status_code=422, detail="runs and interval must be given together"
            )
        drip = DripFeed(runs=runs, interval_minutes=interval)

    payload = OrderCreate(
        service_code=row["code"], target=link, quantity=quantity, drip_feed=drip
    )
    order, _created = await place_order(
        request, user, payload, api_key_id=api_key_id
    )
    return {"order": order.public_id}


async def _order_status(
    db: Database, user_id: int, public_id: str
) -> dict[str, Any] | None:
    """The standard status object for one of the owner's orders."""
    row = await db.fetchone(
        "SELECT * FROM orders WHERE public_id = ? AND user_id = ?",
        (public_id, user_id),
    )
    if row is None:
        return None
    quantity = int(row["quantity"])
    delivered = row["delivered_quantity"]
    if delivered is not None:
        remains = max(0, quantity - int(delivered))
    elif row["status"] == OrderStatus.COMPLETED.value:
        remains = 0
    else:
        remains = quantity
    return {
        "charge": cents_to_decimal(int(row["charge_cents"])),
        "start_count": 0,
        "status": _STANDARD_STATUS.get(row["status"], "Pending"),
        "remains": remains,
        "currency": CURRENCY,
    }


async def _status(
    request: Request,
    db: Database,
    user: User,
    params: dict[str, Any],
    api_key_id: int | None,
) -> dict[str, Any]:
    """One order, or a map of order -> status for a comma-separated batch."""
    batch = _text(params.get("orders"))
    if batch:
        references = [part.strip() for part in batch.split(",") if part.strip()]
        if not references:
            raise HTTPException(status_code=422, detail="orders is empty")
        if len(references) > MAX_BATCH_ORDERS:
            raise HTTPException(
                status_code=422,
                detail=f"at most {MAX_BATCH_ORDERS} orders per request",
            )
        result: dict[str, Any] = {}
        for reference in references:
            payload = await _order_status(db, user.id, reference)
            result[reference] = (
                payload if payload is not None else _error("order not found")
            )
        return result

    single = _text(params.get("order"))
    if not single:
        raise HTTPException(status_code=422, detail="order or orders is required")
    payload = await _order_status(db, user.id, single)
    return payload if payload is not None else _error("order not found")


async def _balance(
    request: Request,
    db: Database,
    user: User,
    params: dict[str, Any],
    api_key_id: int | None,
) -> dict[str, Any]:
    row = await db.fetchone(
        "SELECT balance_cents FROM users WHERE id = ?", (user.id,)
    )
    balance = int(row["balance_cents"]) if row is not None else 0
    return {"balance": cents_to_decimal(balance), "currency": CURRENCY}


async def _refill(
    request: Request,
    db: Database,
    user: User,
    params: dict[str, Any],
    api_key_id: int | None,
) -> dict[str, Any]:
    """Request a refill through the shared customer refill rules."""
    reference = _text(params.get("order"))
    if not reference:
        raise HTTPException(status_code=422, detail="order is required")
    _order, row = await request_refill(request.app.state.queue, user.id, reference)
    return {"refill": row["id"]}


async def _cancel(
    request: Request,
    db: Database,
    user: User,
    params: dict[str, Any],
    api_key_id: int | None,
) -> dict[str, Any]:
    """Cancel up to ``MAX_BATCH_ORDERS`` of the owner's pending orders."""
    raw = _text(params.get("orders")) or _text(params.get("order"))
    if not raw:
        raise HTTPException(status_code=422, detail="orders is required")
    references = [part.strip() for part in raw.split(",") if part.strip()]
    if not references:
        raise HTTPException(status_code=422, detail="orders is empty")
    if len(references) > MAX_BATCH_ORDERS:
        raise HTTPException(
            status_code=422, detail=f"at most {MAX_BATCH_ORDERS} orders per request"
        )
    queue = request.app.state.queue
    result: dict[str, Any] = {}
    for reference in references:
        order = await queue.get_user_order(user.id, reference)
        if order is None:
            result[reference] = _error("order not found")
            continue
        cancelled = await queue.cancel(
            order.id, reason="cancelled via reseller API", actor=user
        )
        if cancelled:
            result[reference] = {"status": "canceled"}
        else:
            result[reference] = _error(
                f"order in status {order.status.value} cannot be cancelled"
            )
    return {"cancel": result}


#: Every action ``POST /api/v2`` can run. This registry is the single source of
#: truth the API dashboard documentation is built from, so a new action cannot
#: be added without appearing in ``GET /api-section/docs``.
ActionHandler = Callable[
    [Request, Database, User, dict[str, Any], "int | None"], Awaitable[Any]
]

ACTION_HANDLERS: dict[str, ActionHandler] = {
    "services": _services,
    "add": _add,
    "status": _status,
    "balance": _balance,
    "refill": _refill,
    "cancel": _cancel,
}


@router.post("/v2")
async def api_v2(request: Request) -> JSONResponse:
    """One endpoint for the whole reseller API (form or JSON body)."""
    db: Database = request.app.state.db
    settings = request.app.state.settings
    limiter = request.app.state.ratelimit
    params = await _request_params(request)
    raw_key = _text(params.get("key"))
    action = _text(params.get("action")).lower()

    key_row = await find_active(db, raw_key) if raw_key else None
    # Per API key; an unauthenticated caller is bucketed by its IP instead.
    identity = (
        f"apikey:{key_row['key_hash']}"
        if key_row is not None
        else f"apiip:{client_ip(request, trust_proxy=settings.trust_proxy_headers)}"
    )
    allowed, retry_after = limiter.hit(identity, per_min=settings.rate_api_per_min)
    if not allowed:
        return JSONResponse(
            status_code=429,
            content=_error("rate limit exceeded"),
            headers={"Retry-After": str(retry_after)},
        )

    if key_row is None:
        return _ok(_error("invalid or revoked API key"))
    user_row = await db.fetchone("SELECT * FROM users WHERE id = ?", (key_row["user_id"],))
    if user_row is None:
        return _ok(_error("invalid or revoked API key"))
    user = User.from_row(user_row)
    if user.status is UserStatus.BANNED:
        return _ok(_error("account is banned"))
    await touch(db, key_row["id"])

    handler = ACTION_HANDLERS.get(action)
    if handler is None:
        return _ok(_error(f"unknown action: {action or '(missing)'}"))
    try:
        payload = await handler(request, db, user, params, int(key_row["id"]))
        return _ok(payload)
    except HTTPException as exc:
        return _ok(_error(str(exc.detail)))
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        message = str(first.get("msg", "invalid request"))
        field = ".".join(str(part) for part in first.get("loc", ()))
        return _ok(_error(f"{field}: {message}".lstrip(": ")))
