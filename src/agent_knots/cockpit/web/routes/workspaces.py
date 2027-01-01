"""Workspace (Project) CRUD routes.

A workspace is "managed" when agent-knots created its directory under
config.workspaces_root() and therefore owns it — either by cloning a
repo there, or by making an empty folder. The alternative, and what
every workspace was before managed clones existed, is pointing
`repository` straight at a directory the user already had.

The distinction only ever governs who owns the path. `repository` still
means "the directory sessions work in" in both cases, so nothing
downstream of here has to care which kind it is.
"""

import re
import shutil
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from agent_knots.cockpit.web.decorators import raises_as
from agent_knots.cockpit.web.models import (
    CreateWorkspaceRequest,
    PushBranchRequest,
    UpdateWorkspaceRequest,
)
from agent_knots.config import workspaces_root as _workspaces_root
from agent_knots.gitutil import (
    clone_into_async,
    init_repo,
    push_branch_async,
    repo_name_from_source,
    unique_clone_dir,
)
from agent_knots.playground import ManifestError, has_manifest, read_manifest
from agent_knots.project.models import Project
from agent_knots.project.store import ProjectStore
from agent_knots.storage import project_store, task_store
from agent_knots.workspace_cleanup import remove_for_workspace


def _workspace_to_response(w: Project) -> dict:
    from agent_knots.container.config import find_repo_dockerfile

    has_dockerfile = find_repo_dockerfile(w.repository, w.container_dockerfile) is not None
    return {
        "id": w.id,
        "name": w.name,
        "description": w.description,
        "repository": w.repository,
        "source": w.source,
        "managed": w.managed,
        "runtime": w.runtime,
        "container_image": w.container_image,
        "container_dockerfile": w.container_dockerfile,
        "container_network": w.container_network,
        "container_memory": w.container_memory,
        "container_cpus": w.container_cpus,
        "has_repo_dockerfile": has_dockerfile,
        "provider": w.provider,
        "finish_action": w.finish_action,
        "finish_when": w.finish_when,
        "tags": w.tags,
        "auto_assign": w.auto_assign,
        "max_concurrent": w.max_concurrent,
        "workflow": w.workflow,
        "custom_instructions": w.custom_instructions,
        "read_repo_instructions": w.read_repo_instructions,
        "default_branch": w.default_branch,
        "archived": w.archived,
        "created_at": w.created_at,
    }


def _unique_project_id(store: ProjectStore, name: str) -> str:
    """Slugify a workspace name into an id, deduping against existing
    workspaces — lets the create-workspace dialog drop the id field
    entirely and just ask for a name."""
    base = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-") or "workspace"
    candidate = base
    n = 2
    while store.get(candidate) is not None:
        candidate = f"{base}-{n}"
        n += 1
    return candidate


async def provision_managed_dir(source: str, workspace_id: str, init_git: bool = False) -> str:
    """Create the directory a managed workspace will live in.

    Clone `source` if given, otherwise make an empty folder. Returns the
    path. Raises HTTPException(400) on a failed clone, having cleaned up
    the partial directory first — provisioning happens before the
    workspace record exists precisely so a failure leaves neither half
    behind.

    Shared with the playground route, which needs exactly this and would
    otherwise reimplement it slightly differently.
    """
    dest = unique_clone_dir(
        _workspaces_root(), repo_name_from_source(source, fallback=workspace_id),
    )
    if source:
        result = await clone_into_async(source, dest)
        if not result.ok:
            shutil.rmtree(dest, ignore_errors=True)
            raise HTTPException(status_code=400, detail=f"Clone failed: {result.failed_reason}")
        return result.path

    dest.mkdir(parents=True, exist_ok=True)
    if init_git:
        init_repo(dest)
    return str(dest)


def seed_from_manifest(repo: Path, workspace_id: str) -> int:
    """Import a playground repo's shipped tasks. Returns how many landed.

    A repo without a manifest is the normal case, not an error — this
    only ever fires for the demo playground. A repo *with* an unreadable
    one is worth failing loudly on, since the caller explicitly asked to
    seed and a silently empty board would be baffling.

    Tasks keep their original ids (see playground.read_manifest for why
    that matters), so re-importing the same repo into a second workspace
    would collide. Already-present ids are skipped rather than
    overwritten: whatever is on the board now is the user's, possibly
    with real progress on it.
    """
    if not has_manifest(repo):
        return 0

    try:
        tasks = read_manifest(repo, workspace_id)
    except ManifestError as e:
        raise HTTPException(status_code=400, detail=f"Playground manifest: {e}") from e

    store = task_store()
    seeded = 0
    for task in tasks:
        if store.get(task.id) is not None:
            continue
        store.create(task)
        seeded += 1
    return seeded


def create_router(session_manager: Any = None) -> APIRouter:
    router = APIRouter()

    @router.get("/api/workspaces")
    async def list_workspaces(include_archived: bool = Query(False)):
        """List workspaces (projects). Archived workspaces are hidden by
        default — pass include_archived=true (Settings' management view) to
        see them too."""
        store = project_store()
        workspaces = store.list()
        if not include_archived:
            workspaces = [w for w in workspaces if not w.archived]
        return {"workspaces": [_workspace_to_response(w) for w in workspaces]}

    @router.get("/api/workspaces/{workspace_id}")
    async def get_workspace(workspace_id: str):
        """Get a single workspace's detail."""
        store = project_store()
        ws = store.get(workspace_id)
        if ws is None:
            raise HTTPException(status_code=404, detail="Workspace not found")
        return _workspace_to_response(ws)

    @router.post("/api/workspaces")
    @raises_as(409)
    async def create_workspace(body: CreateWorkspaceRequest):
        """Create a new workspace.

        managed=true provisions the directory before the workspace
        record exists: clone `repository` if one was given, otherwise
        make an empty folder. Provisioning first means a failed clone
        leaves nothing behind at all — no half-made workspace pointing
        at a directory that isn't a usable repo.

        It defaults to false so existing API callers keep getting a
        path used verbatim. The create-workspace dialog passes true,
        which is what makes managed the default a user sees.
        """
        store = project_store()
        workspace_id = body.id or _unique_project_id(store, body.name)
        source = body.repository.strip()
        repository = source
        managed = body.managed

        # Checked up front rather than left to store.create()'s own
        # ValueError: by then we'd have already cloned, and the 409
        # would strand a directory nothing points at. Only reachable
        # when body.id was supplied — _unique_project_id can't collide.
        if store.get(workspace_id) is not None:
            raise HTTPException(
                status_code=409, detail=f"Workspace {workspace_id!r} already exists",
            )

        if managed:
            repository = await provision_managed_dir(source, workspace_id, body.init_git)

        ws = Project(
            id=workspace_id,
            name=body.name,
            description=body.description,
            repository=repository,
            source=source if managed else "",
            managed=managed,
            runtime=body.runtime,
            container_image=body.container_image.strip(),
            container_dockerfile=body.container_dockerfile.strip(),
            container_network=body.container_network.strip(),
            container_memory=body.container_memory.strip(),
            container_cpus=float(body.container_cpus or 0.0),
            provider=body.provider,
            finish_action=body.finish_action,
            finish_when=body.finish_when,
            tags=body.tags,
            auto_assign=body.auto_assign,
            max_concurrent=max(1, min(20, int(body.max_concurrent))),
            custom_instructions=body.custom_instructions,
            read_repo_instructions=body.read_repo_instructions,
        )
        store.create(ws)

        seeded = 0
        if body.seed_tasks and repository:
            seeded = seed_from_manifest(Path(repository), ws.id)

        if ws.auto_assign and session_manager is not None:
            from agent_knots.workflows.dispatcher import schedule_dispatch_soon

            schedule_dispatch_soon(session_manager, ws.id)

        return {
            "status": "ok", "id": ws.id, "repository": ws.repository,
            "managed": ws.managed, "seeded_tasks": seeded,
        }

    @router.patch("/api/workspaces/{workspace_id}")
    async def update_workspace(workspace_id: str, body: UpdateWorkspaceRequest):
        """Update a workspace."""
        store = project_store()
        ws = store.get(workspace_id)
        if ws is None:
            raise HTTPException(status_code=404, detail="Workspace not found")
        if body.name is not None:
            ws.name = body.name
        if body.description is not None:
            ws.description = body.description
        if body.repository is not None:
            # A managed workspace's path is ours: we created it, we
            # clean it up, and sessions/branches/review all point into
            # it. Repointing would orphan real code on disk rather than
            # move anything, so it's refused outright.
            if ws.managed and body.repository != ws.repository:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "This workspace's folder is managed by agent-knots and can't be "
                        "repointed. Create a new workspace instead."
                    ),
                )
            ws.repository = body.repository
        if body.runtime is not None:
            ws.runtime = body.runtime
        if body.container_image is not None:
            ws.container_image = body.container_image.strip()
        if body.container_dockerfile is not None:
            ws.container_dockerfile = body.container_dockerfile.strip()
        if body.container_network is not None:
            ws.container_network = body.container_network.strip()
        if body.container_memory is not None:
            ws.container_memory = body.container_memory.strip()
        if body.container_cpus is not None:
            ws.container_cpus = max(0.0, float(body.container_cpus or 0.0))
        if body.provider is not None:
            ws.provider = body.provider
        if body.finish_action is not None:
            ws.finish_action = body.finish_action
        if body.finish_when is not None:
            ws.finish_when = body.finish_when
        if body.tags is not None:
            ws.tags = body.tags
        if body.auto_assign is not None:
            ws.auto_assign = body.auto_assign
        if body.max_concurrent is not None:
            ws.max_concurrent = max(1, min(20, int(body.max_concurrent)))
        if body.archived is not None:
            ws.archived = body.archived
        if body.custom_instructions is not None:
            ws.custom_instructions = body.custom_instructions
        if body.read_repo_instructions is not None:
            ws.read_repo_instructions = body.read_repo_instructions
        store.update(ws)
        if ws.auto_assign and not ws.archived and session_manager is not None and (
            body.auto_assign is True or body.max_concurrent is not None
        ):
            from agent_knots.workflows.dispatcher import schedule_dispatch_soon

            schedule_dispatch_soon(session_manager, ws.id)
        return {"status": "ok"}

    @router.post("/api/workspaces/{workspace_id}/dispatch")
    async def dispatch_workspace_queue(workspace_id: str):
        """Immediately run one auto-dispatch pass for this workspace."""
        store = project_store()
        ws = store.get(workspace_id)
        if ws is None:
            raise HTTPException(status_code=404, detail="Workspace not found")
        if session_manager is None:
            return {"dispatched": []}
        from agent_knots.workflows.dispatcher import dispatch_workspace

        dispatched = await dispatch_workspace(session_manager, ws.id)
        return {"dispatched": dispatched}

    @router.delete("/api/workspaces/{workspace_id}")
    @raises_as(404)
    async def delete_workspace(workspace_id: str, delete_files: bool = Query(False)):
        """Delete a workspace record.

        The directory is left alone unless delete_files is passed, and
        even then only for a managed workspace. A managed clone holds
        real code that may not be pushed anywhere, and an unmanaged
        workspace's folder was never ours in the first place — same
        principle the wastebin applies to session working dirs.

        Its task worktrees under ~/.agent-knots/worktrees always go
        (branches stay), except one a live session is working in.
        """
        store = project_store()
        ws = store.get(workspace_id)
        store.delete(workspace_id)

        # Its task worktrees under ~/.agent-knots/worktrees would
        # otherwise never be found again. Before the clone goes, so git
        # can tidy its own records.
        removed_worktrees: list[str] = []
        if ws is not None:
            sessions = session_manager.active if session_manager is not None else []
            removed_worktrees = await remove_for_workspace(ws, sessions)

        removed_files = False
        if delete_files and ws is not None and ws.managed and ws.repository:
            shutil.rmtree(ws.repository, ignore_errors=True)
            removed_files = True
        return {
            "status": "ok", "removed_files": removed_files,
            "removed_worktrees": removed_worktrees,
        }

    @router.post("/api/workspaces/{workspace_id}/push")
    async def push_workspace_branch(workspace_id: str, body: PushBranchRequest):
        """Push a branch from this workspace to its remote.

        Deliberately separate from Review's approve: approving commits,
        and nothing leaves the machine until someone asks for it here.
        """
        store = project_store()
        ws = store.get(workspace_id)
        if ws is None:
            raise HTTPException(status_code=404, detail="Workspace not found")
        if not ws.repository:
            raise HTTPException(status_code=400, detail="Workspace has no repository")

        result = await push_branch_async(Path(ws.repository), body.branch, body.remote)
        if not result.ok:
            raise HTTPException(status_code=400, detail=f"Push failed: {result.failed_reason}")
        return {"status": "pushed", "branch": result.branch, "remote": result.remote}

    return router
