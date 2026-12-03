"""Prompt routes: the built-in prompts, custom instructions, and previews
of the assembled prompt (see prompts.py for how it's put together)."""

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from agent_knots import prompt_library, prompts
from agent_knots.prompts import BUILTINS, LEAD_ROLE, MODES, PromptContext

PREVIEW_KINDS = (LEAD_ROLE, *MODES)

# Stands in for a real task in a Settings preview.
EXAMPLE_TASK = (
    "## Current Task\n"
    "(When an agent works on a task, its title, description, acceptance criteria, "
    "steps and recent progress go here.)"
)


class SaveNamedRequest(BaseModel):
    key: str
    name: str
    # Omitted = the text in use now.
    text: str | None = None


class RestoreRequest(BaseModel):
    key: str
    version_id: str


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
        for key in body.overrides or {}:
            if key not in BUILTINS:
                raise HTTPException(status_code=400, detail=f"Unknown prompt {key!r}")
        # Through the library, so every change lands in the prompt's history.
        if body.custom_instructions is not None:
            prompt_library.apply_text(config, prompt_library.CUSTOM_INSTRUCTIONS, body.custom_instructions)
        for key, text in (body.overrides or {}).items():
            prompt_library.apply_text(config, key, text)
        prompts.save_config(config)
        return _config_to_response(config)

    # ── catalogue: history and named saves ───────────────────────────────

    def _key_or_400(key: str) -> str:
        if key not in prompt_library.prompt_keys():
            raise HTTPException(status_code=400, detail=f"Unknown prompt {key!r}")
        return key

    def _saved_to_response(s: prompt_library.SavedPrompt) -> dict[str, Any]:
        return {"id": s.id, "key": s.key, "label": prompt_library.prompt_label(s.key),
                "name": s.name, "text": s.text, "saved_at": s.saved_at}

    @router.get("/api/prompts/history")
    async def prompt_history(key: str = Query(...)):
        """Every saved version of one prompt, newest first."""
        _key_or_400(key)
        return {"versions": [
            {"id": v.id, "text": v.text, "saved_at": v.saved_at, "how": v.how}
            for v in prompt_library.versions(key)
        ]}

    @router.post("/api/prompts/restore")
    async def restore_version(body: RestoreRequest):
        _key_or_400(body.key)
        try:
            config = prompt_library.restore(body.key, body.version_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="Version not found") from exc
        return _config_to_response(config)

    @router.get("/api/prompts/saved")
    async def list_saved(key: str = Query("")):
        if key:
            _key_or_400(key)
        return {"saved": [_saved_to_response(s) for s in prompt_library.saved(key or None)]}

    @router.post("/api/prompts/saved")
    async def save_named(body: SaveNamedRequest):
        _key_or_400(body.key)
        try:
            item = prompt_library.save_named(body.key, body.name, body.text)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _saved_to_response(item)

    @router.delete("/api/prompts/saved/{save_id}")
    async def delete_saved(save_id: str):
        try:
            prompt_library.delete_saved(save_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="Saved prompt not found") from exc
        return {"status": "ok"}

    @router.post("/api/prompts/saved/{save_id}/use")
    async def use_saved(save_id: str):
        try:
            config = prompt_library.use_saved(save_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="Saved prompt not found") from exc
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
            # The workspace's own folder. The lead reads AGENTS.md from
            # here too, but an agent reads its task worktree's copy, so a
            # branch that edits AGENTS.md gives that agent different text
            # than this preview shows (the UI says so).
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
