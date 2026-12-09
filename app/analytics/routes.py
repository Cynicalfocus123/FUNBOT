"""Admin analytics and CSV reporting (read-only).

Every route here is a pure read: nothing in this module writes to the database,
so there are no audit rows to add.

Money is summed and stored as integer cents; a decimal amount only ever appears
at the CSV boundary (via :func:`app.util.cents_to_decimal`).

Cost scaling
------------
``orders.cost_cents`` is what the provider charges for the full quantity. A
partially delivered or refunded order only earned us part of its revenue, so
reporting scales the cost by the same ``(charge - refunded) / charge`` ratio as
revenue. An order with no charge keeps its full cost (we still pay the
provider), which is why profit can go negative on a mispriced service.

Ranges
------
``from``/``to`` are ISO-8601 UTC timestamps or plain ``YYYY-MM-DD`` dates (a
date-only ``to`` includes that whole day). The default window is the last 30
days and no single request may span more than 366 days.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator, Iterable, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from ..auth.deps import require_admin_access
from ..db import Database
from ..models import OrderStatus, TicketStatus
from ..util import cents_to_decimal, iso, utc_now

router = APIRouter(
    prefix="/admin/analytics",
    tags=["analytics"],
    dependencies=[Depends(require_admin_access)],
)

#: Default window when neither boundary is given.
DEFAULT_RANGE_DAYS = 30
#: Hard cap on one request's span (a year plus a leap day).
MAX_RANGE_DAYS = 366
#: Rows fetched per page while streaming a CSV export.
_CSV_PAGE = 500

#: Every status an order can hold, in a stable order for the daily report.
STATUS_KEYS: tuple[str, ...] = tuple(status.value for status in OrderStatus)
#: Statuses that still count as an open support ticket.
_OPEN_TICKET_STATUSES: tuple[str, ...] = (
    TicketStatus.OPEN.value,
    TicketStatus.PENDING_CUSTOMER.value,
    TicketStatus.PENDING_STAFF.value,
)


# --------------------------------------------------------------------------- #
# Ranges
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class DateRange:
    """Inclusive UTC window shared by every report."""

    start: datetime
    end: datetime

    @property
    def start_iso(self) -> str:
        return iso(self.start)

    @property
    def end_iso(self) -> str:
        return iso(self.end)

    @property
    def days(self) -> int:
        return (self.end.date() - self.start.date()).days + 1


def _parse_boundary(value: str, *, end: bool) -> datetime:
    """Parse one boundary; a date-only end covers its whole day."""
    text = (value or "").strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail=f"invalid ISO date: {value!r}"
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    parsed = parsed.astimezone(timezone.utc)
    if end and len(text) == 10:
        parsed = parsed + timedelta(days=1) - timedelta(milliseconds=1)
    return parsed


def resolve_range(from_: str | None, to: str | None) -> DateRange:
    """Build the window for a request, enforcing order and the 366-day cap."""
    end = _parse_boundary(to, end=True) if to else utc_now()
    start = (
        _parse_boundary(from_, end=False)
        if from_
        else end - timedelta(days=DEFAULT_RANGE_DAYS)
    )
    if start > end:
        raise HTTPException(status_code=422, detail="'from' must be before 'to'")
    if end - start > timedelta(days=MAX_RANGE_DAYS):
        raise HTTPException(
            status_code=400,
            detail=f"range must not exceed {MAX_RANGE_DAYS} days",
        )
    return DateRange(start=start, end=end)


def _cost_scaled(prefix: str = "") -> str:
    """SQL expression: cost scaled by the same ratio as net revenue."""
    return (
        f"CASE WHEN {prefix}charge_cents > 0"
        f" THEN ({prefix}cost_cents * ({prefix}charge_cents - {prefix}refunded_cents)"
        f" + {prefix}charge_cents / 2) / {prefix}charge_cents"
        f" ELSE {prefix}cost_cents END"
    )


def _margin_bps(profit_cents: int, revenue_cents: int) -> int:
    return (profit_cents * 10000 // revenue_cents) if revenue_cents > 0 else 0


def _average_cents(total_cents: int, count: int) -> int:
    if count <= 0:
        return 0
    return (total_cents + count // 2) // count


def _refund_rate_pct(refunded_cents: int, charged_cents: int) -> float:
    if charged_cents <= 0:
        return 0.0
    return round(refunded_cents * 100.0 / charged_cents, 2)


# --------------------------------------------------------------------------- #
# 1. Summary
# --------------------------------------------------------------------------- #
@router.get("/summary")
async def summary(
    request: Request,
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = None,
) -> dict[str, Any]:
    """Revenue, cost, profit, margin, order value and account activity."""
    db: Database = request.app.state.db
    rng = resolve_range(from_, to)

    totals = await db.fetchone(
        "SELECT COUNT(*) AS orders,"
        " COALESCE(SUM(charge_cents - refunded_cents), 0) AS revenue_cents,"
        f" COALESCE(SUM({_cost_scaled()}), 0) AS cost_cents,"
        " COALESCE(SUM(refunded_cents), 0) AS refunds_cents"
        " FROM orders WHERE created_at >= ? AND created_at <= ?",
        (rng.start_iso, rng.end_iso),
    )
    new_users = await db.fetchone(
        "SELECT COUNT(*) AS n FROM users WHERE created_at >= ? AND created_at <= ?",
        (rng.start_iso, rng.end_iso),
    )
    buyers = await db.fetchone(
        "SELECT COUNT(DISTINCT user_id) AS n FROM orders"
        " WHERE created_at >= ? AND created_at <= ? AND user_id IS NOT NULL",
        (rng.start_iso, rng.end_iso),
    )
    deposits = await db.fetchone(
        "SELECT COALESCE(SUM(amount_cents), 0) AS total FROM deposit_requests"
        " WHERE status = 'approved' AND decided_at IS NOT NULL"
        " AND decided_at >= ? AND decided_at <= ?",
        (rng.start_iso, rng.end_iso),
    )

    orders = int(totals["orders"])
    revenue = int(totals["revenue_cents"])
    cost = int(totals["cost_cents"])
    profit = revenue - cost
    margin_bps = _margin_bps(profit, revenue)
    return {
        "range": {"from": rng.start_iso, "to": rng.end_iso, "days": rng.days},
        "orders": orders,
        "revenue_cents": revenue,
        "cost_cents": cost,
        "profit_cents": profit,
        "margin_pct": round(margin_bps / 100.0, 2),
        "margin_bps": margin_bps,
        "average_order_value_cents": _average_cents(revenue, orders),
        "new_users": int(new_users["n"]),
        "active_buyers": int(buyers["n"]),
        "approved_deposits_cents": int(deposits["total"]),
        "refunds_cents": int(totals["refunds_cents"]),
    }


# --------------------------------------------------------------------------- #
# 2. Time series
# --------------------------------------------------------------------------- #
async def _daily_series(db: Database, rng: DateRange) -> list[dict[str, Any]]:
    """One bucket per calendar day, with zero-filled gaps and per-status counts."""
    rows = await db.fetchall(
        "SELECT substr(created_at, 1, 10) AS day, status, COUNT(*) AS n,"
        " COALESCE(SUM(charge_cents - refunded_cents), 0) AS revenue_cents,"
        f" COALESCE(SUM({_cost_scaled()}), 0) AS cost_cents"
        " FROM orders WHERE created_at >= ? AND created_at <= ?"
        " GROUP BY day, status",
        (rng.start_iso, rng.end_iso),
    )
    buckets: dict[str, dict[str, Any]] = {}
    for row in rows:
        bucket = buckets.setdefault(
            row["day"],
            {
                "orders": 0,
                "revenue_cents": 0,
                "cost_cents": 0,
                "statuses": {key: 0 for key in STATUS_KEYS},
            },
        )
        bucket["orders"] += int(row["n"])
        bucket["revenue_cents"] += int(row["revenue_cents"])
        bucket["cost_cents"] += int(row["cost_cents"])
        if row["status"] in bucket["statuses"]:
            bucket["statuses"][row["status"]] = int(row["n"])

    series: list[dict[str, Any]] = []
    day = rng.start.date()
    last = rng.end.date()
    while day <= last:
        key = day.isoformat()
        bucket = buckets.get(key)
        if bucket is None:
            bucket = {
                "orders": 0,
                "revenue_cents": 0,
                "cost_cents": 0,
                "statuses": {status: 0 for status in STATUS_KEYS},
            }
        series.append(
            {
                "date": key,
                "orders": bucket["orders"],
                "revenue_cents": bucket["revenue_cents"],
                "cost_cents": bucket["cost_cents"],
                "profit_cents": bucket["revenue_cents"] - bucket["cost_cents"],
                "statuses": bucket["statuses"],
            }
        )
        day += timedelta(days=1)
    return series


@router.get("/daily")
async def daily(
    request: Request,
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = None,
) -> list[dict[str, Any]]:
    """Revenue/cost/profit and per-status order counts, one row per day."""
    rng = resolve_range(from_, to)
    return await _daily_series(request.app.state.db, rng)


# --------------------------------------------------------------------------- #
# 3. Breakdowns
# --------------------------------------------------------------------------- #
@router.get("/services")
async def services_breakdown(
    request: Request,
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = None,
    limit: int = Query(default=20, ge=1, le=500),
) -> list[dict[str, Any]]:
    """Top services by revenue, with quantity sold and refund rate."""
    rng = resolve_range(from_, to)
    rows = await request.app.state.db.fetchall(
        "SELECT o.service_code AS service_code,"
        " COALESCE(s.name, o.service_code) AS name,"
        " COUNT(*) AS orders,"
        " COALESCE(SUM(o.quantity), 0) AS quantity,"
        " COALESCE(SUM(o.charge_cents - o.refunded_cents), 0) AS revenue_cents,"
        f" COALESCE(SUM({_cost_scaled('o.')}), 0) AS cost_cents,"
        " COALESCE(SUM(o.charge_cents), 0) AS charged_cents,"
        " COALESCE(SUM(o.refunded_cents), 0) AS refunded_cents"
        " FROM orders o LEFT JOIN services s ON s.code = o.service_code"
        " WHERE o.created_at >= ? AND o.created_at <= ?"
        " GROUP BY o.service_code"
        " ORDER BY revenue_cents DESC, orders DESC LIMIT ?",
        (rng.start_iso, rng.end_iso, limit),
    )
    payload: list[dict[str, Any]] = []
    for row in rows:
        revenue = int(row["revenue_cents"])
        cost = int(row["cost_cents"])
        payload.append(
            {
                "service_code": row["service_code"],
                "name": row["name"],
                "orders": int(row["orders"]),
                "quantity": int(row["quantity"]),
                "revenue_cents": revenue,
                "cost_cents": cost,
                "profit_cents": revenue - cost,
                "refund_rate_pct": _refund_rate_pct(
                    int(row["refunded_cents"]), int(row["charged_cents"])
                ),
            }
        )
    return payload


@router.get("/platforms")
async def platforms_breakdown(
    request: Request,
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = None,
) -> list[dict[str, Any]]:
    """The same breakdown grouped by social platform."""
    rng = resolve_range(from_, to)
    rows = await request.app.state.db.fetchall(
        "SELECT platform AS platform, COUNT(*) AS orders,"
        " COALESCE(SUM(quantity), 0) AS quantity,"
        " COALESCE(SUM(charge_cents - refunded_cents), 0) AS revenue_cents,"
        f" COALESCE(SUM({_cost_scaled()}), 0) AS cost_cents,"
        " COALESCE(SUM(charge_cents), 0) AS charged_cents,"
        " COALESCE(SUM(refunded_cents), 0) AS refunded_cents"
        " FROM orders WHERE created_at >= ? AND created_at <= ?"
        " GROUP BY platform ORDER BY revenue_cents DESC, orders DESC",
        (rng.start_iso, rng.end_iso),
    )
    payload: list[dict[str, Any]] = []
    for row in rows:
        revenue = int(row["revenue_cents"])
        cost = int(row["cost_cents"])
        payload.append(
            {
                "platform": row["platform"],
                "orders": int(row["orders"]),
                "quantity": int(row["quantity"]),
                "revenue_cents": revenue,
                "cost_cents": cost,
                "profit_cents": revenue - cost,
                "refund_rate_pct": _refund_rate_pct(
                    int(row["refunded_cents"]), int(row["charged_cents"])
                ),
            }
        )
    return payload


@router.get("/customers")
async def customers_breakdown(
    request: Request,
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = None,
    limit: int = Query(default=20, ge=1, le=500),
) -> list[dict[str, Any]]:
    """Top customers by net spend."""
    rng = resolve_range(from_, to)
    rows = await request.app.state.db.fetchall(
        "SELECT u.public_id AS user_public_id, u.username AS username,"
        " COUNT(*) AS orders,"
        " COALESCE(SUM(o.charge_cents - o.refunded_cents), 0) AS spend_cents,"
        " COALESCE(SUM(o.refunded_cents), 0) AS refunds_cents"
        " FROM orders o JOIN users u ON u.id = o.user_id"
        " WHERE o.created_at >= ? AND o.created_at <= ?"
        " GROUP BY o.user_id ORDER BY spend_cents DESC, orders DESC LIMIT ?",
        (rng.start_iso, rng.end_iso, limit),
    )
    return [
        {
            "user_public_id": row["user_public_id"],
            "username": row["username"],
            "orders": int(row["orders"]),
            "spend_cents": int(row["spend_cents"]),
            "refunds_cents": int(row["refunds_cents"]),
        }
        for row in rows
    ]


# --------------------------------------------------------------------------- #
# 4. Operational health
# --------------------------------------------------------------------------- #
@router.get("/ops")
async def operational_health(request: Request) -> dict[str, Any]:
    """Queue, support and provider signals that need a human today."""
    db: Database = request.app.state.db
    now = utc_now()
    day_ago = iso(now - timedelta(hours=24))

    async def count(sql: str, params: tuple[Any, ...] = ()) -> int:
        row = await db.fetchone(sql, params)
        return int(row["n"]) if row is not None else 0

    providers = await db.fetchall(
        "SELECT code, name, enabled, balance_cents, balance_checked_at, last_error"
        " FROM providers ORDER BY code"
    )
    return {
        "generated_at": iso(now),
        "awaiting_over_24h": await count(
            "SELECT COUNT(*) AS n FROM orders WHERE status = ? AND updated_at <= ?",
            (OrderStatus.AWAITING.value, day_ago),
        ),
        "dead_letter": await count(
            "SELECT COUNT(*) AS n FROM orders WHERE status = ?",
            (OrderStatus.DEAD_LETTER.value,),
        ),
        "failed_last_24h": await count(
            "SELECT COUNT(*) AS n FROM orders WHERE status = ? AND updated_at >= ?",
            (OrderStatus.FAILED.value, day_ago),
        ),
        "open_tickets": await count(
            "SELECT COUNT(*) AS n FROM tickets WHERE status IN (?, ?, ?)",
            _OPEN_TICKET_STATUSES,
        ),
        "pending_deposits": await count(
            "SELECT COUNT(*) AS n FROM deposit_requests WHERE status = 'pending'"
        ),
        "pending_refills": await count(
            "SELECT COUNT(*) AS n FROM refill_requests WHERE status = 'pending'"
        ),
        "providers": [
            {
                "code": row["code"],
                "name": row["name"],
                "enabled": bool(row["enabled"]),
                "balance_cents": row["balance_cents"],
                "balance_checked_at": row["balance_checked_at"],
                "last_error": row["last_error"],
            }
            for row in providers
        ],
    }


# --------------------------------------------------------------------------- #
# 5. CSV export
# --------------------------------------------------------------------------- #
def _csv_cell(value: Any) -> str:
    """One CSV cell, defused against spreadsheet formula injection."""
    text = "" if value is None else str(value)
    if text[:1] in {"=", "+", "-", "@"}:
        return "'" + text
    return text


def _csv_line(cells: Iterable[Any]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow([_csv_cell(cell) for cell in cells])
    return buffer.getvalue()


async def _paged_lines(
    db: Database,
    sql: str,
    params: tuple[Any, ...],
    header: list[str],
    to_cells: Any,
) -> AsyncIterator[str]:
    """Yield a CSV header then pages of rows so memory stays bounded."""
    yield _csv_line(header)
    offset = 0
    while True:
        batch = await db.fetchall(sql, (*params, _CSV_PAGE, offset))
        if not batch:
            return
        for row in batch:
            yield _csv_line(to_cells(row))
        if len(batch) < _CSV_PAGE:
            return
        offset += _CSV_PAGE


async def _orders_csv(db: Database, rng: DateRange) -> AsyncIterator[str]:
    header = [
        "public_id", "created_at", "username", "service_code", "platform",
        "status", "quantity", "charge_usd", "refunded_usd",
        "delivered_quantity",
    ]

    def to_cells(row: Any) -> list[Any]:
        return [
            row["public_id"],
            row["created_at"],
            row["username"],
            row["service_code"],
            row["platform"],
            row["status"],
            row["quantity"],
            cents_to_decimal(row["charge_cents"]),
            cents_to_decimal(row["refunded_cents"]),
            row["delivered_quantity"],
        ]

    async for line in _paged_lines(
        db,
        "SELECT o.public_id, o.created_at, u.username, o.service_code, o.platform,"
        " o.status, o.quantity, o.charge_cents, o.refunded_cents, o.delivered_quantity"
        " FROM orders o LEFT JOIN users u ON u.id = o.user_id"
        " WHERE o.created_at >= ? AND o.created_at <= ?"
        " ORDER BY o.created_at, o.id LIMIT ? OFFSET ?",
        (rng.start_iso, rng.end_iso),
        header,
        to_cells,
    ):
        yield line


async def _daily_csv(db: Database, rng: DateRange) -> AsyncIterator[str]:
    header = [
        "date",
        "orders",
        *[f"orders_{status}" for status in STATUS_KEYS],
        "revenue_usd",
        "cost_usd",
        "profit_usd",
    ]
    yield _csv_line(header)
    for row in await _daily_series(db, rng):
        yield _csv_line(
            [
                row["date"],
                row["orders"],
                *[row["statuses"][status] for status in STATUS_KEYS],
                cents_to_decimal(row["revenue_cents"]),
                cents_to_decimal(row["cost_cents"]),
                cents_to_decimal(row["profit_cents"]),
            ]
        )


async def _services_csv(db: Database, rng: DateRange) -> AsyncIterator[str]:
    header = [
        "service_code", "name", "orders", "quantity", "revenue_usd",
        "cost_usd", "profit_usd", "refund_rate_pct",
    ]
    yield _csv_line(header)
    rows = await db.fetchall(
        "SELECT o.service_code AS service_code,"
        " COALESCE(s.name, o.service_code) AS name,"
        " COUNT(*) AS orders,"
        " COALESCE(SUM(o.quantity), 0) AS quantity,"
        " COALESCE(SUM(o.charge_cents - o.refunded_cents), 0) AS revenue_cents,"
        f" COALESCE(SUM({_cost_scaled('o.')}), 0) AS cost_cents,"
        " COALESCE(SUM(o.charge_cents), 0) AS charged_cents,"
        " COALESCE(SUM(o.refunded_cents), 0) AS refunded_cents"
        " FROM orders o LEFT JOIN services s ON s.code = o.service_code"
        " WHERE o.created_at >= ? AND o.created_at <= ?"
        " GROUP BY o.service_code ORDER BY revenue_cents DESC, orders DESC",
        (rng.start_iso, rng.end_iso),
    )
    for row in rows:
        revenue = int(row["revenue_cents"])
        cost = int(row["cost_cents"])
        yield _csv_line(
            [
                row["service_code"],
                row["name"],
                int(row["orders"]),
                int(row["quantity"]),
                cents_to_decimal(revenue),
                cents_to_decimal(cost),
                cents_to_decimal(revenue - cost),
                _refund_rate_pct(
                    int(row["refunded_cents"]), int(row["charged_cents"])
                ),
            ]
        )


async def _wallet_csv(db: Database, rng: DateRange) -> AsyncIterator[str]:
    header = [
        "id", "created_at", "username", "kind", "amount_usd",
        "balance_after_usd", "order_public_id", "note",
    ]

    def to_cells(row: Any) -> list[Any]:
        return [
            row["id"],
            row["created_at"],
            row["username"],
            row["kind"],
            cents_to_decimal(row["amount_cents"]),
            cents_to_decimal(row["balance_after_cents"]),
            row["order_public_id"],
            row["note"],
        ]

    async for line in _paged_lines(
        db,
        "SELECT w.id, w.created_at, u.username, w.kind, w.amount_cents,"
        " w.balance_after_cents, o.public_id AS order_public_id, w.note"
        " FROM wallet_transactions w"
        " LEFT JOIN users u ON u.id = w.user_id"
        " LEFT JOIN orders o ON o.id = w.order_id"
        " WHERE w.created_at >= ? AND w.created_at <= ?"
        " ORDER BY w.created_at, w.id LIMIT ? OFFSET ?",
        (rng.start_iso, rng.end_iso),
        header,
        to_cells,
    ):
        yield line


@router.get("/export.csv")
async def export_csv(
    request: Request,
    report: Literal["orders", "daily", "services", "wallet"] = Query(default="orders"),
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = None,
) -> StreamingResponse:
    """Stream one report as UTF-8 CSV with a header row.

    Money is converted from integer cents to decimal dollars at this boundary
    only, and every cell that a spreadsheet would execute is prefixed with an
    apostrophe. Ranges over 366 days are refused with ``400``.
    """
    db: Database = request.app.state.db
    rng = resolve_range(from_, to)
    if report == "orders":
        lines: AsyncIterator[str] = _orders_csv(db, rng)
    elif report == "daily":
        lines = _daily_csv(db, rng)
    elif report == "services":
        lines = _services_csv(db, rng)
    else:
        lines = _wallet_csv(db, rng)
    return StreamingResponse(
        lines,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="analytics-{report}.csv"',
        },
    )
