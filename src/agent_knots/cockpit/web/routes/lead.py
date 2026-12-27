"""Lead endpoints: get (or resume, or start) the lead for a workspace.

Talking to a lead afterwards uses the ordinary agent endpoints
(/api/agent/{id}/send, /api/agent/{id}/events, ...). See session/lead.py.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from agent_knots.cockpit.web.routes.agents import _agent_to_response
from agent_knots.session.lead import (
    delete_lead_session,
    get_or_start_lead,
    live_lead,
    resume_lead,
    start_new_lead,
)


class LeadMessage(BaseModel):
    message: str


class LeadRequest(BaseModel):
    # None or "" = the global lead (all workspaces).
    project_id: str | None = None
    # Optional explicit lead session id to resume directly.
    session_id: str | None = None


def create_router(session_manager: Any) -> APIRouter:
    router = APIRouter()

    def _validate_project(project_id: str | None) -> str | None:
        pid = project_id or None
        if pid:
            from agent_knots.storage import project_store

            if project_store().get(pid) is None:
                raise HTTPException(status_code=404, detail="Workspace not found")
        return pid

    @router.post("/api/lead")
    async def open_lead(body: LeadRequest):
        """The lead for a workspace (or the global one): the running one,
        a dormant one resumed with its conversation, or a new one. If
        session_id is given, resume that specific lead conversation."""
        if body.session_id:
            try:
                session, how = await resume_lead(session_manager, body.session_id)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="Lead conversation not found") from exc
            except RuntimeError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {"lead": _agent_to_response(session), "status": how}

        project_id = _validate_project(body.project_id)
        try:
            session, how = await get_or_start_lead(session_manager, project_id)
        except RuntimeError as exc:
            # e.g. no model configured yet
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"lead": _agent_to_response(session), "status": how}

    @router.post("/api/lead/new")
    async def new_lead(body: LeadRequest):
        """Start a fresh lead conversation for this workspace, shelving
        the previous conversation as dormant so it can be resumed later."""
        project_id = _validate_project(body.project_id)
        try:
            session, how = await start_new_lead(session_manager, project_id)
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"lead": _agent_to_response(session), "status": how}

    @router.post("/api/lead/{lead_id}/resume")
    async def resume_lead_route(lead_id: str):
        """Switch to and resume a saved lead conversation (dormant or
        previously ended) with its full transcript and model history."""
        try:
            session, how = await resume_lead(session_manager, lead_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Lead conversation not found") from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"lead": _agent_to_response(session), "status": how}

    @router.delete("/api/lead/{lead_id}")
    async def delete_lead_route(lead_id: str):
        """Permanently delete a saved lead conversation."""
        deleted = await delete_lead_session(session_manager, lead_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Lead conversation not found")
        return {"status": "deleted"}

    @router.post("/api/lead/{lead_id}/message")
    async def message_lead(lead_id: str, body: LeadMessage):
        """Talk to a lead. Unlike /api/agent/{id}/send this never waits on
        or overlaps a running turn: if the lead is busy (working, or
        reading a subagent's report) the message is queued and delivered
        when that turn ends."""
        if not body.message.strip():
            raise HTTPException(status_code=400, detail="Empty message")
        status = await session_manager.deliver(lead_id, body.message, source="user")
        if status == "gone":
            raise HTTPException(status_code=404, detail="Lead not running")
        return {"status": status}

    @router.get("/api/leads")
    async def list_leads_route():
        """Every lead that isn't ended: running now, or dormant and ready
        to resume."""
        from agent_knots.config import db_path
        from agent_knots.session.persist import list_leads

        out = []
        for row in list_leads(db_path()):
            project_id = row.get("project_id") or None
            live = live_lead(session_manager, project_id)
            out.append({
                "id": row["id"],
                "name": row["data"].get("name", ""),
                "project_id": project_id,
                "state": "running" if live is not None and live.id == row["id"] else row["state"],
                "updated_at": row["updated_at"],
            })
        return {"leads": out}

    @router.get("/api/leads/sessions")
    async def list_lead_sessions_route(project: str = Query("")):
        """All lead conversations for a workspace scope ("" = global),
        including active, dormant, and previously stopped sessions, so
        Lead Chat can list and resume any of them."""
        from agent_knots.config import db_path
        from agent_knots.session.persist import list_lead_sessions
        from agent_knots.storage import session_recorder

        session_recorder().flush()
        scope = project or None
        live = live_lead(session_manager, scope)
        rows = list_lead_sessions(db_path(), scope, filter_scope=True)
        out = []
        for row in rows:
            is_live = live is not None and live.id == row["id"]
            tokens = live.tokens_used if is_live else int(row["data"].get("tokens_used") or 0)
            out.append({
                "id": row["id"],
                "name": row["data"].get("name", ""),
                "title": row.get("title", ""),
                "project_id": row.get("project_id") or None,
                "state": "running" if is_live else row["state"],
                "running": bool(live.running) if is_live else False,
                "started_at": row.get("started_at"),
                "updated_at": row.get("updated_at"),
                "tokens_used": tokens,
                "message_count": row.get("message_count", 0),
            })
        return {"sessions": out}

    @router.get("/api/lead")
    async def peek_lead(project: str = Query("")):
        """The workspace's running lead, without starting one."""
        session = live_lead(session_manager, project or None)
        return {"lead": _agent_to_response(session) if session else None}

    return router
