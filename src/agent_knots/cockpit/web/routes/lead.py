"""Lead endpoints: get (or resume, or start) the lead for a workspace.

Talking to a lead afterwards uses the ordinary agent endpoints
(/api/agent/{id}/send, /api/agent/{id}/events, ...). See session/lead.py.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from agent_knots.cockpit.web.routes.agents import _agent_to_response
from agent_knots.session.lead import get_or_start_lead, live_lead


class LeadMessage(BaseModel):
    message: str


class LeadRequest(BaseModel):
    # None or "" = the global lead (all workspaces).
    project_id: str | None = None


def create_router(session_manager: Any) -> APIRouter:
    router = APIRouter()

    @router.post("/api/lead")
    async def open_lead(body: LeadRequest):
        """The lead for a workspace (or the global one): the running one,
        a dormant one resumed with its conversation, or a new one."""
        project_id = body.project_id or None
        if project_id:
            from agent_knots.storage import project_store

            if project_store().get(project_id) is None:
                raise HTTPException(status_code=404, detail="Workspace not found")
        try:
            session, how = await get_or_start_lead(session_manager, project_id)
        except RuntimeError as exc:
            # e.g. no model configured yet
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"lead": _agent_to_response(session), "status": how}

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

    @router.get("/api/lead")
    async def peek_lead(project: str = Query("")):
        """The workspace's running lead, without starting one."""
        session = live_lead(session_manager, project or None)
        return {"lead": _agent_to_response(session) if session else None}

    return router
