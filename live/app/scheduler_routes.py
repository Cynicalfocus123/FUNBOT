"""Admin endpoints for the scheduler (task 13)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from .auth.deps import require_admin_access
from .scheduler import JobAlreadyRunning, Scheduler, UnknownJob
from .util import iso

admin_router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    dependencies=[Depends(require_admin_access)],
)


def _scheduler(request: Request) -> Scheduler:
    scheduler = getattr(request.app.state, "scheduler", None)
    if scheduler is None:  # pragma: no cover - the lifespan always sets it
        raise HTTPException(status_code=503, detail="scheduler is not available")
    return scheduler


@admin_router.get("/jobs")
async def list_jobs(request: Request) -> list[dict[str, Any]]:
    """Registry plus the persisted ``job_runs`` state of every job."""
    scheduler = _scheduler(request)
    rows = await request.app.state.db.fetchall("SELECT * FROM job_runs")
    persisted = {str(row["name"]): dict(row) for row in rows}
    now = iso()
    jobs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for job in scheduler.jobs:
        seen.add(job.name)
        row = persisted.get(job.name, {})
        locked_until = row.get("locked_until")
        jobs.append(
            {
                "name": job.name,
                "interval_seconds": job.interval_seconds,
                "locked_by": row.get("locked_by"),
                "locked_until": locked_until,
                "last_started_at": row.get("last_started_at"),
                "last_finished_at": row.get("last_finished_at"),
                "last_status": row.get("last_status"),
                "last_error": row.get("last_error"),
                "running": bool(locked_until and str(locked_until) >= now),
            }
        )
    for name, row in persisted.items():
        if name in seen:
            continue
        locked_until = row.get("locked_until")
        jobs.append(
            {
                "name": name,
                "interval_seconds": None,
                **row,
                "running": bool(locked_until and str(locked_until) >= now),
            }
        )
    return jobs


@admin_router.post("/jobs/{name}/run")
async def run_job(name: str, request: Request) -> dict[str, Any]:
    """Run one job now, bypassing its interval (but not its lock)."""
    scheduler = _scheduler(request)
    try:
        result = await scheduler.run_job(name, manual=True)
    except UnknownJob as exc:
        raise HTTPException(status_code=404, detail=f"unknown job {name!r}") from exc
    except JobAlreadyRunning as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if result.get("status") == "error":
        raise HTTPException(
            status_code=500, detail=result.get("error") or "job failed"
        )
    return result
