"""Admin-only HTTP routes.

Every route in this router requires either a logged-in admin session or the
legacy ``X-Admin-Key`` header (see :func:`app.auth.deps.require_admin_access`).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from ..auth.deps import require_admin_access
from ..provider_sync import check_balance, poll_open_orders, sync_services
from ..providers.base import ProviderError
from ..providers.registry import UnknownProvider

router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    dependencies=[Depends(require_admin_access)],
)


@router.get("/audit")
async def list_audit(
    request: Request,
    entity_type: str | None = None,
    entity_id: str | None = None,
    actor: str | None = None,
    action: str | None = None,
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = Query(default=None, alias="to"),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[dict[str, Any]]:
    """Newest-first audit trail, optionally filtered."""
    clauses: list[str] = []
    params: list[Any] = []
    if entity_type:
        clauses.append("entity_type = ?")
        params.append(entity_type)
    if entity_id:
        clauses.append("entity_id = ?")
        params.append(entity_id)
    if actor:
        clauses.append("actor_label = ?")
        params.append(actor)
    if action:
        clauses.append("action = ?")
        params.append(action)
    if from_:
        clauses.append("at >= ?")
        params.append(from_)
    if to:
        clauses.append("at <= ?")
        params.append(to)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    params.extend([limit, offset])
    rows = await request.app.state.db.fetchall(
        f"SELECT * FROM audit_log{where} ORDER BY at DESC, id DESC LIMIT ? OFFSET ?",
        params,
    )
    return [dict(row) for row in rows]


# --------------------------------------------------------------------------- #
# Provider accounts
# --------------------------------------------------------------------------- #
async def _provider_adapter(request: Request, code: str):
    row = await request.app.state.db.get_provider(code)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown provider")
    try:
        adapter = request.app.state.registry.get(code)
    except UnknownProvider as exc:
        raise HTTPException(
            status_code=409, detail="provider is not configured or not registered"
        ) from exc
    return row, adapter


@router.get("/providers")
async def list_providers(request: Request) -> list[dict[str, Any]]:
    rows = await request.app.state.db.list_providers()
    return [dict(row) for row in rows]


@router.post("/providers/{code}/sync-services")
async def sync_provider_services(code: str, request: Request) -> dict[str, Any]:
    _row, adapter = await _provider_adapter(request, code)
    try:
        summary = await sync_services(
            request.app.state.db,
            code,
            adapter,
            settings=request.app.state.settings,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown provider") from exc
    except ProviderError as exc:
        raise HTTPException(
            status_code=502, detail=f"provider sync failed: {exc}"
        ) from exc
    return {"provider_code": code, **summary}


@router.post("/providers/{code}/check-balance")
async def check_provider_balance(code: str, request: Request) -> dict[str, Any]:
    _row, adapter = await _provider_adapter(request, code)
    try:
        balance_cents = await check_balance(
            request.app.state.db,
            code,
            adapter,
            settings=request.app.state.settings,
        )
    except ProviderError as exc:
        raise HTTPException(
            status_code=502, detail=f"provider balance check failed: {exc}"
        ) from exc
    return {"provider_code": code, "balance_cents": balance_cents}


@router.post("/providers/poll-now")
async def poll_providers_now(request: Request) -> dict[str, int]:
    updated = await poll_open_orders(
        request.app.state.db,
        request.app.state.queue,
        request.app.state.registry,
    )
    return {"updated": updated}
