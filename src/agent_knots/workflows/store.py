"""SQLite-backed stores for board-stage and default-agent-role config.

Whole-document blobs in state.db (not one-row-per-item) since both are
small, fixed-cardinality lists edited as a whole on the Workflows screen.
"""

from __future__ import annotations

import copy
from typing import Any

from agent_knots.storage.blobs import KEY_ROLES, KEY_STAGES, KEY_WORKFLOWS, get_blob, set_blob
from agent_knots.workflows.models import (
    DEFAULT_ROLES,
    DEFAULT_STAGES,
    DEFAULT_WORKFLOW_ID,
    Role,
    Stage,
    StageActions,
    StageGates,
    Trigger,
    Workflow,
)


def _gates_to_dict(g: StageGates) -> dict[str, Any]:
    return {
        "require_criteria_met": g.require_criteria_met,
        "require_deps_done": g.require_deps_done,
        "require_branch_up_to_date": g.require_branch_up_to_date,
        "require_clean_worktree": g.require_clean_worktree,
        "test_command": g.test_command,
        "test_timeout_s": g.test_timeout_s,
    }


def _gates_from_dict(d: Any) -> StageGates:
    if not isinstance(d, dict):
        return StageGates()
    return StageGates(
        require_criteria_met=bool(d.get("require_criteria_met", False)),
        require_deps_done=bool(d.get("require_deps_done", False)),
        require_branch_up_to_date=bool(d.get("require_branch_up_to_date", False)),
        require_clean_worktree=bool(d.get("require_clean_worktree", False)),
        test_command=str(d.get("test_command") or "").strip(),
        test_timeout_s=max(5, min(3600, int(d.get("test_timeout_s") or 120))),
    )


def _actions_to_dict(a: StageActions) -> dict[str, Any]:
    return {
        "notify_lead": a.notify_lead,
        "notify_message": a.notify_message,
        "shell_command": a.shell_command,
        "shell_timeout_s": a.shell_timeout_s,
        "routine_id": a.routine_id,
    }


def _actions_from_dict(d: Any) -> StageActions:
    if not isinstance(d, dict):
        return StageActions()
    return StageActions(
        notify_lead=bool(d.get("notify_lead", False)),
        notify_message=str(d.get("notify_message") or "").strip(),
        shell_command=str(d.get("shell_command") or "").strip(),
        shell_timeout_s=max(5, min(3600, int(d.get("shell_timeout_s") or 120))),
        routine_id=str(d.get("routine_id") or "").strip(),
    )


def _stage_to_dict(s: Stage) -> dict[str, Any]:
    return {
        "key": s.key, "label": s.label, "statuses": s.statuses,
        "enabled": s.enabled, "required": s.required,
        "gates": _gates_to_dict(s.gates),
        "on_enter": _actions_to_dict(s.on_enter),
    }


def _stage_from_dict(d: dict[str, Any]) -> Stage:
    return Stage(
        key=d["key"], label=d["label"], statuses=d.get("statuses", []),
        enabled=d.get("enabled", True), required=d.get("required", False),
        gates=_gates_from_dict(d.get("gates")),
        on_enter=_actions_from_dict(d.get("on_enter")),
    )


def _role_to_dict(r: Role) -> dict[str, Any]:
    return {
        "key": r.key, "name": r.name, "icon": r.icon, "description": r.description,
        "model": r.model, "provider": r.provider, "trigger": r.trigger.value,
        "prompt": r.prompt, "tools": r.tools, "enabled": r.enabled,
        "advisory": r.advisory,
    }


def _role_from_dict(d: dict[str, Any]) -> Role:
    return Role(
        key=d["key"], name=d["name"], icon=d.get("icon", ""),
        description=d.get("description", ""),
        model=d.get("model", ""), provider=d.get("provider", ""),
        trigger=Trigger(d.get("trigger", "manual")),
        prompt=d.get("prompt", ""), tools=d.get("tools", []),
        enabled=d.get("enabled", False),
        advisory=d.get("advisory", False),
    )


class StagesStore:
    """CRUD for the board-stage config list."""

    def list(self) -> list[Stage]:
        data = get_blob(KEY_STAGES)
        if not isinstance(data, list):
            return copy.deepcopy(DEFAULT_STAGES)
        try:
            return [_stage_from_dict(d) for d in data]
        except KeyError:
            return copy.deepcopy(DEFAULT_STAGES)

    def save(self, stages: list[Stage]) -> None:
        set_blob(KEY_STAGES, [_stage_to_dict(s) for s in stages])

    def toggle(self, key: str, enabled: bool) -> list[Stage]:
        stages = self.list()
        for s in stages:
            if s.key == key:
                if s.required and not enabled:
                    raise ValueError(f"stage {key!r} is required and cannot be disabled")
                s.enabled = enabled
        self.save(stages)
        return stages


class RolesStore:
    """CRUD for the default-agent-role config list."""

    def list(self) -> list[Role]:
        data = get_blob(KEY_ROLES)
        if not isinstance(data, list):
            return copy.deepcopy(DEFAULT_ROLES)
        try:
            return [_role_from_dict(d) for d in data]
        except KeyError:
            return copy.deepcopy(DEFAULT_ROLES)

    def save(self, roles: list[Role]) -> None:
        set_blob(KEY_ROLES, [_role_to_dict(r) for r in roles])

    def get(self, key: str) -> Role | None:
        return next((r for r in self.list() if r.key == key), None)

    def update(self, key: str, **changes: Any) -> Role:
        roles = self.list()
        role = next((r for r in roles if r.key == key), None)
        if role is None:
            raise ValueError(f"role {key!r} not found")
        for field_name, value in changes.items():
            if field_name == "trigger" and value is not None:
                value = Trigger(value)
            if value is not None:
                setattr(role, field_name, value)
        self.save(roles)
        return role

    def enabled_for_trigger(self, trigger: Trigger) -> list[Role]:
        return [r for r in self.list() if r.enabled and r.trigger == trigger]


def _workflow_to_dict(w: Workflow) -> dict[str, Any]:
    return {
        "id": w.id, "name": w.name, "description": w.description,
        "stages": [_stage_to_dict(s) for s in w.stages],
        "roles": [_role_to_dict(r) for r in w.roles],
    }


def _workflow_from_dict(d: dict[str, Any]) -> Workflow:
    return Workflow(
        id=d["id"], name=d.get("name", d["id"]), description=d.get("description", ""),
        stages=[_stage_from_dict(s) for s in d.get("stages", [])] or copy.deepcopy(DEFAULT_STAGES),
        # Absent means an old file: give it the defaults. Present but
        # empty means the workflow has no agents, and stays that way.
        roles=[_role_from_dict(r) for r in d["roles"]] if isinstance(d.get("roles"), list) else copy.deepcopy(DEFAULT_ROLES),
    )


def _slug(name: str) -> str:
    out = "".join(c if c.isalnum() else "-" for c in name.lower())
    return "-".join(p for p in out.split("-") if p)[:40] or "workflow"


class WorkflowStore:
    """Every workflow, as one blob. The first read migrates the old
    single global stage/role config into the default workflow, so an
    existing install keeps its setup."""

    def list(self) -> list[Workflow]:
        data = get_blob(KEY_WORKFLOWS)
        if isinstance(data, list) and data:
            try:
                return [_workflow_from_dict(d) for d in data]
            except (KeyError, ValueError):
                pass
        default = Workflow(
            id=DEFAULT_WORKFLOW_ID, name="Code change",
            description="Draft → Open → In progress → Review → Done, with a human approving review.",
            stages=StagesStore().list(), roles=RolesStore().list(),
        )
        self.save([default])
        return [default]

    def save(self, workflows: list[Workflow]) -> None:
        set_blob(KEY_WORKFLOWS, [_workflow_to_dict(w) for w in workflows])

    def get(self, workflow_id: str) -> Workflow | None:
        return next((w for w in self.list() if w.id == workflow_id), None)

    def default(self) -> Workflow:
        workflows = self.list()
        return next((w for w in workflows if w.id == DEFAULT_WORKFLOW_ID), workflows[0])

    def for_project(self, project_id: str | None) -> Workflow:
        """The workflow a workspace's tasks follow; the default for no
        workspace, an unknown one, or one pointing at a deleted workflow."""
        if project_id:
            from agent_knots.storage import project_store

            project = project_store().get(project_id)
            if project is not None and project.workflow:
                found = self.get(project.workflow)
                if found is not None:
                    return found
        return self.default()

    def create(self, name: str, copy_from: str = "") -> Workflow:
        workflows = self.list()
        base = next((w for w in workflows if w.id == copy_from), None) or self.default()
        taken = {w.id for w in workflows}
        wid, n = _slug(name), 2
        while wid in taken:
            wid, n = f"{_slug(name)}-{n}", n + 1
        new = Workflow(id=wid, name=name.strip() or wid, description=base.description,
                       stages=copy.deepcopy(base.stages), roles=copy.deepcopy(base.roles))
        self.save([*workflows, new])
        return new

    def update(self, workflow: Workflow) -> Workflow:
        for s in workflow.stages:
            if s.required and not s.enabled:
                raise ValueError(f"stage {s.key!r} is required and can't be turned off")
        workflows = self.list()
        if not any(w.id == workflow.id for w in workflows):
            raise ValueError(f"workflow {workflow.id!r} not found")
        self.save([workflow if w.id == workflow.id else w for w in workflows])
        return workflow

    def delete(self, workflow_id: str) -> None:
        """Workspaces on it fall back to the default workflow."""
        if workflow_id == self.default().id:
            raise ValueError("the default workflow can't be deleted")
        self.save([w for w in self.list() if w.id != workflow_id])
