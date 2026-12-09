"""Admin-only HTTP routes.

Every route in this router requires either a logged-in admin session or the
legacy ``X-Admin-Key`` header (see :func:`app.auth.deps.require_admin_access`).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from ..auth.deps import require_admin_access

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
