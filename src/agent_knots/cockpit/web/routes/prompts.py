"""Prompt routes: the built-in prompts, custom instructions, and previews
of the assembled prompt (see prompts.py for how it's put together)."""

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from agent_knots import prompts
from agent_knots.prompts import BUILTINS, LEAD_ROLE, MODES, PromptContext

PREVIEW_KINDS = (LEAD_ROLE, *MODES)

# Stands in for a real task in a Settings preview.
EXAMPLE_TASK = (
    "## Current Task\n"
    "(When an agent works on a task, its title, description, acceptance criteria, "
    "steps and recent progress go here.)"
)


class SavePromptsRequest(BaseModel):
    custom_instructions: str | None = None
    # Built-in key -> new text, or null to reset it to the default.
    overrides: dict[str, str | None] | None = None


def _config_to_response(config: prompts.PromptConfig) -> dict[str, Any]:
    return {
        "custom_instructions": config.custom_instructions,
        "builtins": [
            {
                "key": b.key, "label": b.label, "description": b.description,
                "default": b.default, "text": prompts.builtin_text(b.key, config),
                "edited": b.key in config.overrides,
            }
            for b in BUILTINS.values()
        ],
    }


def create_router(session_manager: Any = None) -> APIRouter:
    router = APIRouter()

    @router.get("/api/prompts")
    async def get_prompts():
        return _config_to_response(prompts.load_config())

    @router.put("/api/prompts")
    async def save_prompts(body: SavePromptsRequest):
        config = prompts.load_config()
        if body.custom_instructions is not None:
            config.custom_instructions = body.custom_instructions
        for key, text in (body.overrides or {}).items():
            if key not in BUILTINS:
                raise HTTPException(status_code=400, detail=f"Unknown prompt {key!r}")
            prompts.set_override(config, key, text)
        prompts.save_config(config)
        return _config_to_response(config)

    @router.get("/api/prompts/preview")
    async def preview_prompt(
        kind: str = Query("agent"),
        workspace: str = Query(""),
        workflow_role: str = Query(""),
    ):
        """The prompt an agent of this kind would start with, layer by
        layer. A workflow role starts in agent mode with its own prompt."""
        from agent_knots.session.manager import _build_workspace_prompt
        from agent_knots.storage import project_store

        if kind not in PREVIEW_KINDS:
            raise HTTPException(status_code=400, detail=f"kind must be one of {', '.join(PREVIEW_KINDS)}")
        project = project_store().get(workspace) if workspace else None
        if workspace and project is None:
            raise HTTPException(status_code=404, detail="Workspace not found")

        ctx = PromptContext(
            role=LEAD_ROLE if kind == LEAD_ROLE else "",
            mode="agent" if kind == LEAD_ROLE else kind,
            project_id=workspace or None,
            working_dir=project.repository if project else None,
            workspace_context=_build_workspace_prompt(project) if project else "",
            task_context="" if kind == LEAD_ROLE else EXAMPLE_TASK,
        )
        if workflow_role:
            from agent_knots.workflows.store import WorkflowStore

            role = next(
                (r for r in WorkflowStore().for_project(workspace or None).roles if r.key == workflow_role),
                None,
            )
            if role is None:
                raise HTTPException(status_code=404, detail="Workflow role not found")
            ctx.role, ctx.mode, ctx.session_prompt = role.key, "agent", role.prompt

        layers = [layer.to_dict() for layer in prompts.build_layers(ctx)]
        for layer in layers:
            if layer["key"] == "task":
                layer["source"] = "example"
        return {"layers": layers}

    @router.get("/api/agent/{agent_id}/prompt")
    async def agent_prompt(agent_id: str):
        """A running session's prompt as it stands now, layer by layer.
        Edits made since its last turn show here and reach it on its next one."""
        if session_manager is None or session_manager.get(agent_id) is None:
            raise HTTPException(status_code=404, detail="Only a running agent has a prompt to show")
        return {"layers": [layer.to_dict() for layer in session_manager.prompt_layers(agent_id)]}

    return router
