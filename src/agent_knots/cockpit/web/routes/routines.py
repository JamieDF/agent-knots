"""REST API for scheduled routines and their run history."""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from agent_knots.scheduler import (
    ALL_CONFIGURABLE_TOOLS,
    Routine,
    describe_cron,
    new_routine_id,
    preview_cron_times,
    validate_cron,
)
from agent_knots.scheduler.runner import _running_ids, run_routine
from agent_knots.scheduler.store import compute_next_run
from agent_knots.storage import project_store, routine_store


class CreateRoutineRequest(BaseModel):
    name: str
    description: str = ""
    project_id: str = ""
    enabled: bool = True
    trigger_kind: str = "cron"
    cron_expr: str = "0 9 * * *"
    run_at: float | None = None
    poll_interval_minutes: int = 15
    git_branch: str = ""
    git_remote: bool = False
    command: str = ""
    command_timeout_s: int = 120
    agent_mode: str = "read_only"
    allowed_tools: list[str] = []
    prompt: str = ""
    provider: str = ""
    model: str = ""
    delivery: str = "lead"


class UpdateRoutineRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    project_id: str | None = None
    enabled: bool | None = None
    trigger_kind: str | None = None
    cron_expr: str | None = None
    run_at: float | None = None
    poll_interval_minutes: int | None = None
    git_branch: str | None = None
    git_remote: bool | None = None
    command: str | None = None
    command_timeout_s: int | None = None
    agent_mode: str | None = None
    allowed_tools: list[str] | None = None
    prompt: str | None = None
    provider: str | None = None
    model: str | None = None
    delivery: str | None = None


class ValidateCronRequest(BaseModel):
    expr: str


def _trigger_label(r: Routine) -> str:
    if r.trigger_kind == "cron":
        return describe_cron(r.cron_expr)
    if r.trigger_kind == "git_poll":
        branch = r.git_branch or "default branch"
        where = "origin" if r.git_remote else "local"
        return f"On new commits ({where} {branch}, every {r.poll_interval_minutes}m)"
    if r.trigger_kind == "once":
        return "One-shot"
    return r.trigger_kind


def _routine_to_response(r: Routine, *, include_runs: int = 0) -> dict[str, Any]:
    d = r.to_dict()
    d["trigger_label"] = _trigger_label(r)
    d["running"] = r.id in _running_ids
    if include_runs > 0:
        d["recent_runs"] = [run.to_dict() for run in routine_store().list_runs(r.id, limit=include_runs)]
    return d


def create_router(session_manager: Any) -> APIRouter:
    router = APIRouter()

    @router.get("/api/routines")
    async def list_routines(project: str = Query("")):
        items = routine_store().list(project_id=project or None)
        return {
            "routines": [_routine_to_response(r, include_runs=3) for r in items],
            "tools": list(ALL_CONFIGURABLE_TOOLS),
        }

    @router.post("/api/routines/validate-cron")
    async def validate_cron_route(body: ValidateCronRequest):
        try:
            normalized = validate_cron(body.expr)
            upcoming = preview_cron_times(normalized, count=3)
            return {
                "valid": True,
                "normalized": normalized,
                "label": describe_cron(normalized),
                "next_runs": upcoming,
            }
        except ValueError as exc:
            return {"valid": False, "error": str(exc), "next_runs": []}

    @router.post("/api/routines")
    async def create_routine(body: CreateRoutineRequest):
        project_id = body.project_id.strip()
        if project_id and project_store().get(project_id) is None:
            raise HTTPException(status_code=404, detail="Workspace not found")

        routine = Routine(
            id=new_routine_id(),
            name=body.name.strip(),
            description=body.description.strip(),
            project_id=project_id,
            enabled=body.enabled,
            trigger_kind=body.trigger_kind,
            cron_expr=body.cron_expr,
            run_at=body.run_at,
            poll_interval_minutes=body.poll_interval_minutes,
            git_branch=body.git_branch.strip(),
            git_remote=body.git_remote,
            command=body.command,
            command_timeout_s=body.command_timeout_s,
            agent_mode=body.agent_mode,
            allowed_tools=list(body.allowed_tools),
            prompt=body.prompt,
            provider=body.provider.strip(),
            model=body.model.strip(),
            delivery=body.delivery,
        )
        try:
            routine_store().create(routine)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _routine_to_response(routine, include_runs=3)

    @router.get("/api/routines/{routine_id}")
    async def get_routine(routine_id: str, limit: int = Query(30, ge=1, le=200)):
        routine = routine_store().get(routine_id)
        if routine is None:
            raise HTTPException(status_code=404, detail="Routine not found")
        return _routine_to_response(routine, include_runs=limit)

    @router.patch("/api/routines/{routine_id}")
    async def update_routine(routine_id: str, body: UpdateRoutineRequest):
        store = routine_store()
        routine = store.get(routine_id)
        if routine is None:
            raise HTTPException(status_code=404, detail="Routine not found")

        updates = body.model_dump(exclude_unset=True)
        if "project_id" in updates:
            pid = (updates["project_id"] or "").strip()
            if pid and project_store().get(pid) is None:
                raise HTTPException(status_code=404, detail="Workspace not found")
            updates["project_id"] = pid
        for str_key in ("name", "description", "git_branch", "provider", "model"):
            if str_key in updates and updates[str_key] is not None:
                updates[str_key] = updates[str_key].strip()

        schedule_changed = any(
            k in updates for k in ("enabled", "trigger_kind", "cron_expr", "run_at", "poll_interval_minutes")
        )
        branch_changed = any(k in updates for k in ("project_id", "git_branch", "git_remote"))

        for key, value in updates.items():
            setattr(routine, key, value)

        if branch_changed:
            routine.last_git_sha = ""

        if schedule_changed:
            if not routine.enabled:
                routine.next_run_at = None
            elif routine.trigger_kind == "once" and routine.run_at is not None:
                routine.next_run_at = routine.run_at
            else:
                try:
                    routine.next_run_at = compute_next_run(routine, after=time.time())
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc

        try:
            store.save(routine)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _routine_to_response(routine, include_runs=3)

    @router.delete("/api/routines/{routine_id}")
    async def delete_routine(routine_id: str):
        if not routine_store().delete(routine_id):
            raise HTTPException(status_code=404, detail="Routine not found")
        return {"status": "ok"}

    @router.post("/api/routines/{routine_id}/run")
    async def trigger_routine_now(routine_id: str):
        try:
            run = await run_routine(session_manager, routine_id, reason="manual", force=True)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Routine not found") from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        updated = routine_store().get(routine_id)
        return {
            "run": run.to_dict(),
            "routine": _routine_to_response(updated, include_runs=5) if updated else None,
        }

    @router.get("/api/routines/{routine_id}/runs")
    async def list_routine_runs(routine_id: str, limit: int = Query(30, ge=1, le=200)):
        if routine_store().get(routine_id) is None:
            raise HTTPException(status_code=404, detail="Routine not found")
        return {"runs": [r.to_dict() for r in routine_store().list_runs(routine_id, limit=limit)]}

    return router
