"""Container runtime status, settings, image build, and prune API routes."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException

from agent_knots import settings as settings_mod
from agent_knots.cockpit.web.models import (
    BuildContainerImageRequest,
    SaveContainerSettingsRequest,
)
from agent_knots.container import (
    IMAGE_PRESETS,
    NETWORK_MODES,
    cleanup_orphaned_containers,
    detect_engine,
    ensure_image,
    list_managed_containers,
    list_managed_images,
    prune_unused_images,
    sandbox_dockerfile_path,
    sandbox_image_tag,
)
from agent_knots.container import (
    load as load_container_settings,
)
from agent_knots.container import (
    save as save_container_settings,
)
from agent_knots.container.config import find_repo_dockerfile
from agent_knots.container.engine import workspace_image_tag
from agent_knots.session.runtime import VALID_RUNTIMES, set_runtime_type
from agent_knots.storage import project_store


def create_router(session_manager: Any = None) -> APIRouter:
    router = APIRouter()

    @router.get("/api/containers/status")
    async def container_status():
        """Host Docker/Podman detection, container defaults, presets, and cached images."""
        cfg = load_container_settings()
        app_settings = settings_mod.load()
        info = await asyncio.to_thread(detect_engine, cfg.engine)
        images = (
            await asyncio.to_thread(list_managed_images, info.engine)
            if info.available else []
        )
        live_sessions = list(getattr(session_manager, "active", []) or [])
        live_ids = {s.id for s in live_sessions}
        active_containers = [
            {
                "session_id": s.id,
                "session_name": s.name,
                "project_id": s.project_id,
                **s._container.to_dict(),
            }
            for s in live_sessions
            if getattr(s, "_container", None) is not None
        ]
        all_managed = (
            await asyncio.to_thread(list_managed_containers, info.engine)
            if info.available else []
        )
        orphaned_containers = [
            ct for ct in all_managed
            if not ct["session_id"] or ct["session_id"] not in live_ids
        ]
        return {
            "engine": info.to_dict(),
            "default_runtime": app_settings.agent.runtime or "inprocess",
            "sandbox_image_tag": sandbox_image_tag(),
            "settings": {
                "engine": cfg.engine,
                "default_image": cfg.default_image,
                "network_mode": cfg.network_mode,
                "memory_limit": cfg.memory_limit,
                "cpu_limit": cfg.cpu_limit,
                "pids_limit": cfg.pids_limit,
                "auto_build_sandbox": cfg.auto_build_sandbox,
            },
            "presets": IMAGE_PRESETS,
            "network_modes": list(NETWORK_MODES),
            "images": images,
            "active_containers": active_containers,
            "orphaned_containers": orphaned_containers,
        }

    @router.put("/api/containers/settings")
    async def update_container_settings(body: SaveContainerSettingsRequest):
        """Update global container defaults and optionally global runtime."""
        cfg = load_container_settings()
        if body.engine is not None:
            cfg.engine = body.engine
        if body.default_image is not None:
            cfg.default_image = body.default_image
        if body.network_mode is not None:
            if body.network_mode not in NETWORK_MODES:
                raise HTTPException(
                    status_code=422,
                    detail=f"Invalid network_mode {body.network_mode!r}; expected one of {NETWORK_MODES}",
                )
            cfg.network_mode = body.network_mode
        if body.memory_limit is not None:
            cfg.memory_limit = body.memory_limit
        if body.cpu_limit is not None:
            cfg.cpu_limit = body.cpu_limit
        if body.pids_limit is not None:
            cfg.pids_limit = body.pids_limit
        if body.auto_build_sandbox is not None:
            cfg.auto_build_sandbox = body.auto_build_sandbox
        saved = save_container_settings(cfg)

        app_settings = settings_mod.load()
        if body.default_runtime is not None:
            if body.default_runtime not in VALID_RUNTIMES:
                raise HTTPException(
                    status_code=422,
                    detail=f"Invalid runtime {body.default_runtime!r}; expected one of {VALID_RUNTIMES}",
                )
            app_settings.agent.runtime = body.default_runtime
            settings_mod.save(app_settings)
            set_runtime_type(body.default_runtime)

        return {
            "status": "ok",
            "default_runtime": app_settings.agent.runtime or "inprocess",
            "settings": {
                "engine": saved.engine,
                "default_image": saved.default_image,
                "network_mode": saved.network_mode,
                "memory_limit": saved.memory_limit,
                "cpu_limit": saved.cpu_limit,
                "pids_limit": saved.pids_limit,
                "auto_build_sandbox": saved.auto_build_sandbox,
            },
        }

    @router.post("/api/containers/build")
    async def build_container_image(body: BuildContainerImageRequest):
        """Build or rebuild the default sandbox image or a workspace's Dockerfile image."""
        cfg = load_container_settings()
        info = await asyncio.to_thread(detect_engine, cfg.engine)
        if not info.available:
            raise HTTPException(status_code=400, detail=info.error or "No container engine available")

        if body.workspace_id:
            ws = project_store().get(body.workspace_id)
            if ws is None:
                raise HTTPException(status_code=404, detail="Workspace not found")
            df = find_repo_dockerfile(ws.repository, ws.container_dockerfile)
            if df is None:
                raise HTTPException(
                    status_code=400,
                    detail="No Dockerfile found in this workspace (.agent-knots/Dockerfile).",
                )
            tag = workspace_image_tag(ws.id, df)
            ctx = Path(ws.repository).resolve()
        else:
            df = sandbox_dockerfile_path()
            tag = sandbox_image_tag()
            ctx = df.parent

        try:
            result = await asyncio.to_thread(
                ensure_image,
                info.engine,
                tag,
                dockerfile=df,
                context_dir=ctx,
                force_rebuild=body.force,
            )
        except RuntimeError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return result

    @router.post("/api/containers/prune")
    async def prune_container_images():
        """Remove unused `agent-knots-*` container images."""
        cfg = load_container_settings()
        info = await asyncio.to_thread(detect_engine, cfg.engine)
        if not info.available:
            raise HTTPException(status_code=400, detail=info.error or "No container engine available")
        removed = await asyncio.to_thread(prune_unused_images, info.engine)
        return {"removed": removed}

    @router.post("/api/containers/cleanup")
    async def cleanup_container_orphans():
        """Force-remove orphaned `agent-knots.managed=true` containers left from prior runs."""
        cfg = load_container_settings()
        info = await asyncio.to_thread(detect_engine, cfg.engine)
        if not info.available:
            raise HTTPException(status_code=400, detail=info.error or "No container engine available")
        live_ids = {s.id for s in (getattr(session_manager, "active", []) or [])}
        removed = await asyncio.to_thread(
            cleanup_orphaned_containers, info.engine, active_session_ids=live_ids,
        )
        return {"removed": removed}

    return router
