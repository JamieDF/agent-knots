"""Container runtime support (Docker / Podman) for isolated agent execution."""

from agent_knots.container.config import (
    IMAGE_PRESETS,
    NETWORK_MODES,
    ContainerSettings,
    ContainerSpec,
    load,
    resolve_container_spec,
    save,
)
from agent_knots.container.engine import (
    ContainerHandle,
    EngineInfo,
    cleanup_orphaned_containers,
    detect_engine,
    ensure_image,
    list_managed_containers,
    list_managed_images,
    prune_unused_images,
    sandbox_dockerfile_path,
    sandbox_image_tag,
    start_session_container,
)

__all__ = [
    "ContainerHandle",
    "ContainerSettings",
    "ContainerSpec",
    "EngineInfo",
    "IMAGE_PRESETS",
    "NETWORK_MODES",
    "cleanup_orphaned_containers",
    "detect_engine",
    "ensure_image",
    "list_managed_containers",
    "list_managed_images",
    "load",
    "prune_unused_images",
    "resolve_container_spec",
    "sandbox_dockerfile_path",
    "sandbox_image_tag",
    "save",
    "start_session_container",
]
