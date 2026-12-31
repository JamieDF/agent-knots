"""Workflows API: named workflows (stages + agent roles), which workspace
uses which, and the per-workspace stages the board draws."""

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from agent_knots.cockpit.web.decorators import raises_as
from agent_knots.cockpit.web.models import ToggleRequest, UpdateRoleRequest
from agent_knots.storage import project_store
from agent_knots.workflows.models import Trigger, Workflow
from agent_knots.workflows.store import (
    WorkflowStore,
    _actions_to_dict,
    _gates_to_dict,
    _role_from_dict,
    _stage_from_dict,
)


def _role_to_response(role) -> dict:
    return {
        "key": role.key,
        "name": role.name,
        "icon": role.icon,
        "description": role.description,
        "model": role.model,
        "provider": role.provider,
        "trigger": role.trigger.value,
        "prompt": role.prompt,
        "tools": role.tools,
        "enabled": role.enabled,
        "advisory": role.advisory,
    }


def _stage_to_response(s) -> dict:
    return {
        "key": s.key,
        "label": s.label,
        "statuses": s.statuses,
        "enabled": s.enabled,
        "required": s.required,
        "gates": _gates_to_dict(s.gates),
        "on_enter": _actions_to_dict(s.on_enter),
    }


def _workflow_to_response(w: Workflow, store: WorkflowStore) -> dict:
    default_id = store.default().id
    projects = project_store().list()
    used_by = [p.id for p in projects if (p.workflow or default_id) == w.id
               or (p.workflow and store.get(p.workflow) is None and w.id == default_id)]
    return {
        "id": w.id, "name": w.name, "description": w.description,
        "is_default": w.id == default_id,
        "stages": [_stage_to_response(s) for s in w.stages],
        "roles": [_role_to_response(r) for r in w.roles],
        "used_by": used_by,
    }


class CreateWorkflowRequest(BaseModel):
    name: str
    copy_from: str = ""


class SaveWorkflowRequest(BaseModel):
    name: str
    description: str = ""
    stages: list[dict]
    roles: list[dict]


class AssignWorkflowRequest(BaseModel):
    workspaces: list[str]


def create_router() -> APIRouter:
    router = APIRouter()

    # ── workflows ───────────────────────────────────────────────────────

    @router.get("/api/workflows")
    async def list_workflows():
        store = WorkflowStore()
        return {"workflows": [_workflow_to_response(w, store) for w in store.list()]}

    @router.post("/api/workflows")
    async def create_workflow(body: CreateWorkflowRequest):
        """A new workflow, starting as a copy of `copy_from` (or the default)."""
        if not body.name.strip():
            raise HTTPException(status_code=422, detail="A workflow needs a name")
        store = WorkflowStore()
        return _workflow_to_response(store.create(body.name, body.copy_from), store)

    @router.get("/api/workflows/{workflow_id}")
    async def get_workflow(workflow_id: str):
        store = WorkflowStore()
        w = store.get(workflow_id)
        if w is None:
            raise HTTPException(status_code=404, detail="Workflow not found")
        return _workflow_to_response(w, store)

    @router.put("/api/workflows/{workflow_id}")
    async def save_workflow(workflow_id: str, body: SaveWorkflowRequest):
        """Replace a workflow's name, description, stages and roles. Task
        statuses are untouched: a task keeps its status whatever the
        workflow now says about it."""
        store = WorkflowStore()
        if store.get(workflow_id) is None:
            raise HTTPException(status_code=404, detail="Workflow not found")
        try:
            stages = [_stage_from_dict(s) for s in body.stages]
            roles = [_role_from_dict(r) for r in body.roles]
        except (KeyError, ValueError) as e:
            raise HTTPException(status_code=422, detail=f"Invalid stage or role: {e}") from e
        if not stages:
            raise HTTPException(status_code=422, detail="A workflow needs at least one stage")
        try:
            saved = store.update(Workflow(id=workflow_id, name=body.name.strip() or workflow_id,
                                          description=body.description, stages=stages, roles=roles))
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
        return _workflow_to_response(saved, store)

    @router.delete("/api/workflows/{workflow_id}")
    @raises_as(400)
    async def delete_workflow(workflow_id: str):
        """Workspaces that used it move to the default workflow."""
        store = WorkflowStore()
        if store.get(workflow_id) is None:
            raise HTTPException(status_code=404, detail="Workflow not found")
        store.delete(workflow_id)
        projects = project_store()
        for p in projects.list():
            if p.workflow == workflow_id:
                p.workflow = ""
                projects.update(p)
        return {"status": "ok"}

    @router.put("/api/workflows/{workflow_id}/workspaces")
    async def assign_workflow(workflow_id: str, body: AssignWorkflowRequest):
        """Exactly these workspaces use this workflow. Workspaces that used
        it and aren't listed go back to the default."""
        store = WorkflowStore()
        if store.get(workflow_id) is None:
            raise HTTPException(status_code=404, detail="Workflow not found")
        default_id = store.default().id
        projects = project_store()
        for p in projects.list():
            want = p.id in body.workspaces
            uses = (p.workflow or default_id) == workflow_id
            if want and not uses:
                p.workflow = "" if workflow_id == default_id else workflow_id
                projects.update(p)
            elif uses and not want and workflow_id != default_id:
                p.workflow = ""
                projects.update(p)
        w = store.get(workflow_id)
        assert w is not None
        return _workflow_to_response(w, store)

    # ── stages and roles (the board, and older callers) ─────────────────

    @router.get("/api/stages")
    async def list_stages(project: str = Query("")):
        """The stages of the workflow this workspace uses (the default
        workflow for no workspace)."""
        w = WorkflowStore().for_project(project or None)
        return {"stages": [_stage_to_response(s) for s in w.stages], "workflow": w.id}

    @router.post("/api/stages/{key}/toggle")
    @raises_as(400)
    async def toggle_stage(key: str, body: ToggleRequest, workflow: str = Query("")):
        store = WorkflowStore()
        w = store.get(workflow) if workflow else store.default()
        if w is None:
            raise HTTPException(status_code=404, detail="Workflow not found")
        for s in w.stages:
            if s.key == key:
                s.enabled = body.enabled
        store.update(w)
        return {"stages": [_stage_to_response(s) for s in w.stages]}

    @router.get("/api/roles")
    async def list_roles(workflow: str = Query("")):
        store = WorkflowStore()
        w = store.get(workflow) if workflow else store.default()
        if w is None:
            raise HTTPException(status_code=404, detail="Workflow not found")
        return {"roles": [_role_to_response(r) for r in w.roles]}

    @router.patch("/api/roles/{key}")
    @raises_as(404)
    async def update_role(key: str, body: UpdateRoleRequest, workflow: str = Query("")):
        store = WorkflowStore()
        w = store.get(workflow) if workflow else store.default()
        role = next((r for r in (w.roles if w else []) if r.key == key), None)
        if w is None or role is None:
            raise ValueError(f"role {key!r} not found")
        for name, value in body.model_dump(exclude_unset=True).items():
            if value is not None:
                if name == "trigger":
                    try:
                        value = Trigger(value)
                    except ValueError:
                        raise HTTPException(status_code=422, detail=f"{value!r} is not a valid trigger")
                setattr(role, name, value)
        store.update(w)
        return _role_to_response(role)

    return router
