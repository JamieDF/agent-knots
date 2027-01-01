"""Container runtime settings and per-workspace/per-task resolution.

Stored in SQLite config blobs (`KEY_CONTAINER = "container"`), following
the same pattern as `settings.py` and `runs.py`.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from agent_knots.storage.blobs import get_blob, set_blob

KEY_CONTAINER = "container"

# Network modes:
# - "isolated": Docker --internal bridge (no outbound internet, host preview works)
# - "bridge":   normal outbound internet + host preview
# - "none":     no network interface at all (maximum air-gap, no preview)
NETWORK_MODES = ("isolated", "bridge", "none")

ENGINES = ("auto", "docker", "podman")

IMAGE_PRESETS: list[dict[str, str]] = [
    {
        "id": "",
        "label": "agent-knots sandbox (default)",
        "description": "Built-in Debian image with git, Python 3, uv, Node.js, npm, ripgrep, jq, build-essential.",
    },
    {
        "id": "python:3.12-slim",
        "label": "Python 3.12 (slim)",
        "description": "Lightweight official Python 3.12 image.",
    },
    {
        "id": "node:22-bookworm",
        "label": "Node.js 22 (Bookworm)",
        "description": "Official Node 22 LTS with npm, yarn, and build tools.",
    },
    {
        "id": "golang:1.23-bookworm",
        "label": "Go 1.23 (Bookworm)",
        "description": "Official Go toolchain on Debian Bookworm.",
    },
    {
        "id": "rust:1-bookworm",
        "label": "Rust (Bookworm)",
        "description": "Official Rust + Cargo toolchain.",
    },
    {
        "id": "ubuntu:24.04",
        "label": "Ubuntu 24.04 LTS",
        "description": "Minimal Ubuntu base image.",
    },
]


@dataclass
class ContainerSettings:
    """Global defaults for container-isolated agent sessions."""

    engine: str = "auto"                # auto | docker | podman
    default_image: str = ""             # "" = built-in Dockerfile.sandbox
    network_mode: str = "isolated"      # isolated | bridge | none
    memory_limit: str = "2g"            # e.g. "2g", "4g", "512m"
    cpu_limit: float = 2.0              # e.g. 2.0 cores
    pids_limit: int = 256               # fork-bomb cap
    auto_build_sandbox: bool = True     # build built-in/repo Dockerfile on demand


@dataclass
class ContainerSpec:
    """Resolved container launch spec for a single session."""

    engine_pref: str = "auto"
    image: str = ""                     # explicit image tag or "" (use built-in sandbox)
    dockerfile: str = ""                # absolute path to Dockerfile if building from repo
    context_dir: str = ""               # build context directory when dockerfile is set
    workspace_id: str = ""              # used to tag repo-built images
    network_mode: str = "isolated"
    memory_limit: str = "2g"
    cpu_limit: float = 2.0
    pids_limit: int = 256
    auto_build: bool = True


def _clean_network(value: str, fallback: str = "isolated") -> str:
    v = (value or "").strip().lower()
    return v if v in NETWORK_MODES else fallback


def _clean_engine(value: str, fallback: str = "auto") -> str:
    v = (value or "").strip().lower()
    return v if v in ENGINES else fallback


def _clean_memory(value: str, fallback: str = "2g") -> str:
    v = (value or "").strip().lower()
    if not v:
        return fallback
    # Accept plain digits or digits + k/m/g/b suffix.
    if v[-1] in ("b", "k", "m", "g") and v[:-1].isdigit() and int(v[:-1]) > 0:
        return v
    if v.isdigit() and int(v) > 0:
        return v
    return fallback


def _clean_cpus(value: Any, fallback: float = 2.0) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return fallback
    if num <= 0:
        return fallback
    return min(64.0, round(num, 2))


def _clean_pids(value: Any, fallback: int = 256) -> int:
    try:
        num = int(value)
    except (TypeError, ValueError):
        return fallback
    if num < 16:
        return fallback
    return min(8192, num)


def load() -> ContainerSettings:
    """Load global container settings from SQLite blobs."""
    raw = get_blob(KEY_CONTAINER)
    if not isinstance(raw, dict):
        return ContainerSettings()
    return ContainerSettings(
        engine=_clean_engine(str(raw.get("engine", "auto"))),
        default_image=str(raw.get("default_image", "") or "").strip(),
        network_mode=_clean_network(str(raw.get("network_mode", "isolated"))),
        memory_limit=_clean_memory(str(raw.get("memory_limit", "2g"))),
        cpu_limit=_clean_cpus(raw.get("cpu_limit", 2.0)),
        pids_limit=_clean_pids(raw.get("pids_limit", 256)),
        auto_build_sandbox=bool(raw.get("auto_build_sandbox", True)),
    )


def save(cfg: ContainerSettings) -> ContainerSettings:
    """Persist global container settings after normalizing fields."""
    cleaned = ContainerSettings(
        engine=_clean_engine(cfg.engine),
        default_image=(cfg.default_image or "").strip(),
        network_mode=_clean_network(cfg.network_mode),
        memory_limit=_clean_memory(cfg.memory_limit),
        cpu_limit=_clean_cpus(cfg.cpu_limit),
        pids_limit=_clean_pids(cfg.pids_limit),
        auto_build_sandbox=bool(cfg.auto_build_sandbox),
    )
    set_blob(KEY_CONTAINER, asdict(cleaned))
    return cleaned


def find_repo_dockerfile(repo_root: str | None, configured_path: str = "") -> Path | None:
    """Resolve a workspace Dockerfile path safely inside `repo_root`.

    Checks `configured_path` first if provided; otherwise looks for
    `.agent-knots/Dockerfile`. Refuses paths that escape `repo_root`.
    """
    if not repo_root:
        return None
    root = Path(repo_root).resolve()
    if not root.is_dir():
        return None
    rel = (configured_path or "").strip() or ".agent-knots/Dockerfile"
    candidate = (root / rel).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    if candidate.is_file():
        return candidate
    return None


def resolve_container_spec(
    *,
    project: Any = None,
    task: Any = None,
    working_dir: str | None = None,
    settings: ContainerSettings | None = None,
) -> ContainerSpec:
    """Resolve effective container spec: task > workspace > global defaults."""
    cfg = settings or load()

    task_image = (getattr(task, "container_image", "") or "").strip()
    task_network = (getattr(task, "container_network", "") or "").strip()

    ws_id = getattr(project, "id", "") or ""
    ws_repo = getattr(project, "repository", "") or working_dir or ""
    ws_image = (getattr(project, "container_image", "") or "").strip()
    ws_dockerfile = (getattr(project, "container_dockerfile", "") or "").strip()
    ws_network = (getattr(project, "container_network", "") or "").strip()
    ws_memory = (getattr(project, "container_memory", "") or "").strip()
    ws_cpus = getattr(project, "container_cpus", 0.0) or 0.0

    # Precedence: task image > explicit workspace image > repo Dockerfile > global default image > built-in sandbox
    chosen_image = task_image or ws_image
    dockerfile_path = ""
    context_dir = ""

    if not chosen_image:
        df = find_repo_dockerfile(ws_repo, ws_dockerfile)
        if df is not None:
            dockerfile_path = str(df)
            context_dir = str(Path(ws_repo).resolve())
        else:
            chosen_image = cfg.default_image

    network = _clean_network(task_network or ws_network, fallback=cfg.network_mode)
    memory = _clean_memory(ws_memory, fallback=cfg.memory_limit)
    cpus = _clean_cpus(ws_cpus, fallback=cfg.cpu_limit) if ws_cpus else cfg.cpu_limit

    return ContainerSpec(
        engine_pref=cfg.engine,
        image=chosen_image,
        dockerfile=dockerfile_path,
        context_dir=context_dir,
        workspace_id=ws_id,
        network_mode=network,
        memory_limit=memory,
        cpu_limit=cpus,
        pids_limit=cfg.pids_limit,
        auto_build=cfg.auto_build_sandbox,
    )
