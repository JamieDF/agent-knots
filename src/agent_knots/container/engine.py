"""Docker / Podman container lifecycle, hardened execution, and image management."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_knots.container.config import ContainerSpec
from agent_knots.container.forwarder import PortForwarder
from agent_knots.sandbox_tools import _truncate, scrub_secrets

logger = logging.getLogger(__name__)

ISOLATED_NETWORK_NAME = "agent-knots-isolated"
MANAGED_LABEL = "agent-knots.managed=true"
CONTAINER_WORKDIR = "/workspace"
CONTAINER_HOME = "/tmp/ak-home"


@dataclass
class EngineInfo:
    """Detected host container engine."""

    available: bool
    engine: str = ""        # "docker" | "podman" | ""
    version: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "engine": self.engine,
            "version": self.version,
            "error": self.error,
        }


def sandbox_dockerfile_path() -> Path:
    return Path(__file__).resolve().parent / "Dockerfile.sandbox"


def _file_sha12(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def sandbox_image_tag() -> str:
    """Content-hashed tag for the built-in sandbox Dockerfile."""
    return f"agent-knots-sandbox:{_file_sha12(sandbox_dockerfile_path())}"


def workspace_image_tag(workspace_id: str, dockerfile_path: Path) -> str:
    slug = re.sub(r"[^a-z0-9_.-]+", "-", (workspace_id or "ws").lower()).strip("-") or "ws"
    return f"agent-knots-ws-{slug}:{_file_sha12(dockerfile_path)}"


def _probe_binary(binary: str) -> EngineInfo:
    if shutil.which(binary) is None:
        return EngineInfo(available=False, error=f"{binary} is not installed")
    try:
        res = subprocess.run(
            [binary, "info", "--format", "{{.ServerVersion}}"],
            capture_output=True, text=True, timeout=5,
        )
    except Exception as exc:
        return EngineInfo(available=False, error=f"{binary} check failed: {exc}")
    if res.returncode != 0:
        err = (res.stderr or res.stdout or "").strip().splitlines()
        msg = err[-1] if err else f"{binary} daemon is not running"
        return EngineInfo(available=False, error=msg)
    version = (res.stdout or "").strip()
    if not version:
        # Podman formats version under .Version.Version
        try:
            v = subprocess.run(
                [binary, "--version"], capture_output=True, text=True, timeout=5,
            )
            version = (v.stdout or "").strip()
        except Exception:
            version = "ready"
    return EngineInfo(available=True, engine=binary, version=version)


def detect_engine(preferred: str = "auto") -> EngineInfo:
    """Find an available, responsive Docker or Podman engine."""
    pref = (preferred or "auto").strip().lower()
    if pref in ("docker", "podman"):
        return _probe_binary(pref)

    docker = _probe_binary("docker")
    if docker.available:
        return docker
    podman = _probe_binary("podman")
    if podman.available:
        return podman
    return EngineInfo(
        available=False,
        error="Neither Docker nor Podman is available and running. Install Docker or Podman to use Container runtime.",
    )


def _image_exists(engine: str, tag: str) -> bool:
    try:
        res = subprocess.run(
            [engine, "image", "inspect", tag],
            capture_output=True, text=True, timeout=10,
        )
        return res.returncode == 0
    except Exception:
        return False


def ensure_image(
    engine: str,
    image: str,
    *,
    dockerfile: Path | None = None,
    context_dir: Path | None = None,
    force_rebuild: bool = False,
) -> dict[str, Any]:
    """Ensure `image` exists locally, building from `dockerfile` if needed.

    When `dockerfile` is provided, builds locally if missing or `force_rebuild=True`.
    When `dockerfile` is None (a stock/custom registry image), returns immediately
    if present locally, or pulls it with `docker pull`.
    """
    t0 = time.monotonic()
    if not force_rebuild and _image_exists(engine, image):
        return {"image": image, "built": False, "duration_s": round(time.monotonic() - t0, 2), "output": ""}

    if dockerfile is not None:
        ctx = str(context_dir or dockerfile.parent)
        cmd = [
            engine, "build",
            "-t", image,
            "-f", str(dockerfile),
            "--label", MANAGED_LABEL,
            ctx,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        combined = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
        if res.returncode != 0:
            tail = combined[-2000:] if len(combined) > 2000 else combined
            raise RuntimeError(f"Failed to build container image {image!r}: {tail}")
        # Auto-prune superseded older hash tags for this same managed repo
        # (e.g. older agent-knots-sandbox:* or agent-knots-ws-<id>:*) so
        # editing Dockerfiles never silently accumulates stale image layers.
        repo_prefix = image.split(":", 1)[0]
        if repo_prefix.startswith("agent-knots-"):
            _prune_superseded_tags(engine, repo_prefix, keep_tag=image)
        return {
            "image": image,
            "built": True,
            "duration_s": round(time.monotonic() - t0, 2),
            "output": combined[-4000:],
        }

    # Stock or external image: pull if not present.
    res = subprocess.run([engine, "pull", image], capture_output=True, text=True, timeout=600)
    combined = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
    if res.returncode != 0:
        tail = combined[-2000:] if len(combined) > 2000 else combined
        raise RuntimeError(f"Failed to pull container image {image!r}: {tail}")
    return {
        "image": image,
        "built": True,
        "duration_s": round(time.monotonic() - t0, 2),
        "output": combined[-4000:],
    }


def list_managed_images(engine: str) -> list[dict[str, str]]:
    """List locally cached `agent-knots-*` images."""
    try:
        res = subprocess.run(
            [
                engine, "images",
                "--filter", "reference=agent-knots-*",
                "--format", "{{json .}}",
            ],
            capture_output=True, text=True, timeout=10,
        )
    except Exception:
        return []
    if res.returncode != 0:
        return []
    images: list[dict[str, str]] = []
    for line in (res.stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        repo = row.get("Repository", "")
        tag = row.get("Tag", "")
        images.append({
            "name": f"{repo}:{tag}" if tag else repo,
            "id": row.get("ID", ""),
            "size": row.get("Size", ""),
            "created": row.get("CreatedSince", row.get("CreatedAt", "")),
        })
    return images


def _prune_superseded_tags(engine: str, repo_prefix: str, *, keep_tag: str) -> list[str]:
    """Remove older unused tags belonging to `repo_prefix` after a fresh build."""
    in_use: set[str] = set()
    try:
        ps = subprocess.run(
            [engine, "ps", "-a", "--filter", f"label={MANAGED_LABEL}", "--format", "{{.Image}}"],
            capture_output=True, text=True, timeout=10,
        )
        if ps.returncode == 0:
            in_use = {line.strip() for line in ps.stdout.splitlines() if line.strip()}
    except Exception:
        pass
    removed: list[str] = []
    for img in list_managed_images(engine):
        name = img["name"]
        if name == keep_tag or name in in_use:
            continue
        if name.split(":", 1)[0] == repo_prefix:
            rm = subprocess.run([engine, "rmi", name], capture_output=True, text=True, timeout=30)
            if rm.returncode == 0:
                removed.append(name)
    return removed


def list_managed_containers(engine: str) -> list[dict[str, str]]:
    """List all containers (running or stopped) created by agent-knots."""
    try:
        res = subprocess.run(
            [
                engine, "ps", "-a",
                "--filter", f"label={MANAGED_LABEL}",
                "--format", "{{json .}}",
            ],
            capture_output=True, text=True, timeout=10,
        )
    except Exception:
        return []
    if res.returncode != 0:
        return []
    out: list[dict[str, str]] = []
    for line in (res.stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        labels = str(row.get("Labels", "") or "")
        m = re.search(r"agent-knots\.session=([^,]+)", labels)
        out.append({
            "id": str(row.get("ID", ""))[:12],
            "name": str(row.get("Names", "")),
            "image": str(row.get("Image", "")),
            "status": str(row.get("Status", row.get("State", ""))),
            "session_id": m.group(1).strip() if m else "",
        })
    return out


def cleanup_orphaned_containers(
    engine: str | None = None,
    *,
    active_session_ids: set[str] | None = None,
) -> list[str]:
    """Force-remove any `agent-knots.managed=true` containers not owned by a live session.

    Safe to run on startup (sweeps leftovers from a crash, kill -9, or reboot)
    or on demand from Settings → Containers. Never touches host files: all
    workspace/worktree files live on the host bind-mount, not in the container.
    """
    eng = engine
    if not eng:
        info = detect_engine("auto")
        if not info.available:
            return []
        eng = info.engine
    active = set(active_session_ids or set())
    removed: list[str] = []
    for ct in list_managed_containers(eng):
        if ct["session_id"] and ct["session_id"] in active:
            continue
        cid = ct["id"] or ct["name"]
        if not cid:
            continue
        try:
            rm = subprocess.run([eng, "rm", "-f", cid], capture_output=True, text=True, timeout=20)
            if rm.returncode == 0:
                removed.append(ct["name"] or cid)
        except Exception:
            pass
    return removed


def prune_unused_images(engine: str, *, keep_tags: set[str] | None = None) -> list[str]:
    """Remove unused `agent-knots-*` images not in `keep_tags` and not used by running containers."""
    keep = set(keep_tags or set())
    keep.add(sandbox_image_tag())

    in_use: set[str] = set()
    try:
        ps = subprocess.run(
            [engine, "ps", "-a", "--filter", f"label={MANAGED_LABEL}", "--format", "{{.Image}}"],
            capture_output=True, text=True, timeout=10,
        )
        if ps.returncode == 0:
            in_use = {line.strip() for line in ps.stdout.splitlines() if line.strip()}
    except Exception:
        pass

    removed: list[str] = []
    for img in list_managed_images(engine):
        name = img["name"]
        if name in keep or name in in_use:
            continue
        rm = subprocess.run([engine, "rmi", name], capture_output=True, text=True, timeout=30)
        if rm.returncode == 0:
            removed.append(name)
    return removed


def ensure_isolated_network(engine: str) -> str:
    """Ensure the internal (no-internet, host-reachable) Docker/Podman network exists.

    Falls back to `"none"` if the engine refuses to create an internal network.
    """
    try:
        chk = subprocess.run(
            [engine, "network", "inspect", ISOLATED_NETWORK_NAME],
            capture_output=True, text=True, timeout=10,
        )
        if chk.returncode == 0:
            return ISOLATED_NETWORK_NAME
        create = subprocess.run(
            [engine, "network", "create", "--internal", ISOLATED_NETWORK_NAME],
            capture_output=True, text=True, timeout=15,
        )
        if create.returncode == 0:
            return ISOLATED_NETWORK_NAME
        logger.warning(
            "Could not create internal container network %s (%s); falling back to --network=none",
            ISOLATED_NETWORK_NAME, (create.stderr or "").strip(),
        )
    except Exception as exc:
        logger.warning("Isolated network setup failed (%s); falling back to --network=none", exc)
    return "none"


def resolve_git_mounts(working_dir: str) -> list[tuple[str, str]]:
    """Return extra `(host_path, container_path)` bind mounts needed for git worktrees.

    Linked git worktrees have a `.git` *file* containing `gitdir: /path/to/repo/.git/worktrees/<name>`.
    Mounting the main repo's `.git` directory at the exact same absolute path inside
    the container allows `git status`/`git diff`/`git commit` inside `/workspace`
    without exposing any other files from the host filesystem.
    """
    wd = Path(working_dir).resolve()
    dot_git = wd / ".git"
    if not dot_git.is_file():
        return []
    try:
        raw = dot_git.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return []
    if not raw.startswith("gitdir:"):
        return []
    gitdir_str = raw.split(":", 1)[1].strip()
    gitdir = Path(gitdir_str)
    if not gitdir.is_absolute():
        gitdir = (wd / gitdir).resolve()
    else:
        gitdir = gitdir.resolve()
    if not gitdir.is_dir():
        return []
    # For `.git/worktrees/<name>`, mount the common `.git` dir (`gitdir.parent.parent`)
    # so git can read objects, refs, HEAD, and config cleanly.
    if gitdir.parent.name == "worktrees" and gitdir.parent.parent.is_dir():
        common = gitdir.parent.parent
        return [(str(common), str(common))]
    return [(str(gitdir), str(gitdir))]


def _inspect_container_ip(engine: str, container_id: str) -> str:
    try:
        res = subprocess.run(
            [
                engine, "inspect",
                "--format", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
                container_id,
            ],
            capture_output=True, text=True, timeout=10,
        )
        if res.returncode == 0:
            ip = (res.stdout or "").strip()
            # Multiple networks concatenate; pick the first valid IPv4 if any.
            m = re.search(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", ip)
            return m.group(0) if m else ""
    except Exception:
        pass
    return ""


@dataclass
class ContainerHandle:
    """Live (or suspended-on-review) container bound to one agent session.

    Host files always live in `workspace_host_dir` (bind-mounted at `/workspace`),
    never inside the container's ephemeral writable layer. That lets us safely
    `suspend()` the container when a task pauses in Review (freeing Docker RAM
    and leaving 0 idle containers overnight) and transparently recreate it via
    `ensure_running()` if the user requests changes or sends a follow-up message.
    """

    engine: str
    container_id: str
    container_name: str
    image: str
    network_mode: str
    container_ip: str
    workspace_host_dir: str
    session_id: str = ""
    spec: ContainerSpec | None = field(default=None, repr=False)
    workspace_container_dir: str = CONTAINER_WORKDIR
    forwards: dict[int, PortForwarder] = field(default_factory=dict, repr=False)
    _suspended: bool = field(default=False, repr=False)
    _stopped: bool = field(default=False, repr=False)
    _lifecycle_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def ensure_running_sync(self) -> None:
        """Recreate the container transparently if it was suspended (e.g. paused
        in Review) or disappeared externally. Raises if the session was permanently stopped."""
        if self._stopped:
            raise RuntimeError("Container has been permanently stopped")
        with self._lifecycle_lock:
            if not self._suspended and self.container_id:
                return
            if self.spec is None:
                raise RuntimeError("Container was suspended and cannot be recreated without a spec")
            fresh = _start_container_sync(
                self.session_id or self.container_name.removeprefix("ak-"),
                self.workspace_host_dir,
                self.spec,
            )
            self.engine = fresh.engine
            self.container_id = fresh.container_id
            self.container_name = fresh.container_name
            self.image = fresh.image
            self.network_mode = fresh.network_mode
            self.container_ip = fresh.container_ip
            self._suspended = False

    async def ensure_running(self) -> None:
        if self._stopped:
            raise RuntimeError("Container has been permanently stopped")
        if not self._suspended and self.container_id:
            return
        await asyncio.to_thread(self.ensure_running_sync)

    async def suspend(self) -> None:
        """Stop & remove the underlying container while keeping the session resumable.

        Used when a task moves to Review: releases Docker resources immediately
        (0 idle containers sitting overnight) while preserving all host worktree
        files and allowing transparent recreation on Review reject / follow-up.
        """
        if self._stopped or self._suspended:
            return
        for fwd in list(self.forwards.values()):
            await fwd.stop()
        self.forwards.clear()
        cid = self.container_id
        self._suspended = True
        self.container_id = ""
        self.container_ip = ""
        if cid:
            try:
                await asyncio.to_thread(
                    subprocess.run,
                    [self.engine, "rm", "-f", cid],
                    capture_output=True, text=True, timeout=20,
                )
            except Exception as exc:
                logger.debug("Container suspend rm -f %s failed: %s", cid, exc)

    def _base_exec_flags(self, env: dict[str, str] | None = None) -> list[str]:
        args = [
            self.engine, "exec",
            "-w", self.workspace_container_dir,
            "-e", f"HOME={CONTAINER_HOME}",
        ]
        if env:
            for k, v in env.items():
                args.extend(["-e", f"{k}={v}"])
        return args

    def exec_command(
        self,
        command: str,
        *,
        timeout: int = 60,
        max_output: int | None = None,
        env: dict[str, str] | None = None,
        cancel_signal: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Execute a shell command inside the container with timeout, cancellation, and secret scrubbing."""
        if self._stopped:
            return {"error": "Container has been stopped", "stdout": "", "stderr": ""}
        if cancel_signal is not None and cancel_signal.is_set():
            return {"error": "Command cancelled", "stdout": "", "stderr": ""}
        if self._suspended or not self.container_id:
            try:
                self.ensure_running_sync()
            except Exception as exc:
                return {"error": scrub_secrets(str(exc), env), "stdout": "", "stderr": ""}

        argv = [
            *self._base_exec_flags(env),
            self.container_id,
            "/bin/sh", "-c", command,
        ]
        try:
            proc = subprocess.Popen(
                argv,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
        except Exception as exc:
            return {"error": scrub_secrets(str(exc), env)}

        try:
            deadline = time.monotonic() + timeout
            while True:
                if cancel_signal is not None and cancel_signal.is_set():
                    proc.kill()
                    stdout, stderr = proc.communicate()
                    return {
                        "error": "Command cancelled",
                        "stdout": _truncate(scrub_secrets(stdout, env), max_output),
                        "stderr": _truncate(scrub_secrets(stderr, env), max_output),
                    }
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    proc.kill()
                    stdout, stderr = proc.communicate()
                    return {
                        "error": f"Command timed out ({timeout}s)",
                        "stdout": _truncate(scrub_secrets(stdout, env), max_output),
                        "stderr": _truncate(scrub_secrets(stderr, env), max_output),
                    }
                try:
                    stdout, stderr = proc.communicate(timeout=min(0.1, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
            return {
                "stdout": _truncate(scrub_secrets(stdout, env), max_output),
                "stderr": _truncate(scrub_secrets(stderr, env), max_output),
                "exit_code": proc.returncode,
            }
        except Exception as exc:
            proc.kill()
            return {"error": scrub_secrets(str(exc), env)}

    def exec_background(
        self,
        command: str,
        *,
        session_id: str = "",
        env: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Start a detached background process inside the container."""
        if self._stopped:
            return {"error": "Container has been stopped"}

        log_path = f"/tmp/ak-bg-{session_id or 'session'}-{uuid.uuid4().hex[:8]}.log"
        # Launch detached inside the container and echo its PID cleanly.
        wrapper = f"nohup /bin/sh -c {json.dumps(command)} >{log_path} 2>&1 </dev/null & echo $!"
        res = self.exec_command(wrapper, timeout=15, env=env)
        if "error" in res:
            return res
        pid_text = (res.get("stdout") or "").strip().splitlines()
        pid = int(pid_text[-1]) if pid_text and pid_text[-1].isdigit() else 0
        return {
            "pid": pid,
            "log_file": log_path,
            "status": (
                f"Started inside container (pid {pid}) — it keeps running after this tool call "
                f"returns and will be cleaned up when the session stops. Check output with "
                f"`tail -n 50 {log_path}` and bind dev servers to 0.0.0.0 for localhost preview."
            ),
        }

    def get_terminal_argv(self) -> list[str]:
        """Interactive PTY command to attach a shell inside this container."""
        return [
            self.engine, "exec", "-it",
            "-w", self.workspace_container_dir,
            "-e", f"HOME={CONTAINER_HOME}",
            "-e", "TERM=xterm-256color",
            self.container_id,
            "/bin/sh", "-c", "if command -v bash >/dev/null 2>&1; then exec bash; else exec sh; fi",
        ]

    async def ensure_port_forward(self, container_port: int) -> dict[str, Any]:
        """Open (or reuse) a loopback forwarder `127.0.0.1:<free> -> container_ip:<port>`."""
        port = int(container_port)
        if port < 1 or port > 65535:
            raise ValueError(f"Invalid port: {port}")
        if self._stopped:
            raise RuntimeError("Container is no longer running")
        if self._suspended or not self.container_id:
            await self.ensure_running()
        if not self.container_ip:
            raise RuntimeError(
                "This container is air-gapped (network=none) and has no IP for localhost preview. "
                "Switch container network to 'isolated' or 'bridge' to enable preview passthrough."
            )
        existing = self.forwards.get(port)
        if existing is not None:
            return existing.to_dict()
        fwd = PortForwarder(self.container_ip, port)
        await fwd.start()
        self.forwards[port] = fwd
        return fwd.to_dict()

    async def stop(self) -> None:
        """Close all preview forwarders and permanently force-remove the container."""
        if self._stopped:
            return
        self._stopped = True
        self._suspended = False
        for fwd in list(self.forwards.values()):
            await fwd.stop()
        self.forwards.clear()
        cid = self.container_id
        self.container_id = ""
        self.container_ip = ""
        if cid:
            try:
                await asyncio.to_thread(
                    subprocess.run,
                    [self.engine, "rm", "-f", cid],
                    capture_output=True, text=True, timeout=20,
                )
            except Exception as exc:
                logger.debug("Container rm -f %s failed: %s", cid, exc)

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine": self.engine,
            "container_id": self.container_id[:12] if self.container_id else "",
            "container_name": self.container_name,
            "image": self.image,
            "network_mode": self.network_mode,
            "container_ip": self.container_ip,
            "suspended": self._suspended,
            "preview_available": bool(self.container_ip) or (self._suspended and self.network_mode != "none"),
            "ports": [f.to_dict() for f in self.forwards.values()],
        }


def _start_container_sync(
    session_id: str,
    working_dir: str,
    spec: ContainerSpec,
) -> ContainerHandle:
    info = detect_engine(spec.engine_pref)
    if not info.available:
        raise RuntimeError(info.error or "No container engine available")
    engine = info.engine

    # Resolve & ensure image exists locally.
    if spec.image:
        image = spec.image
        ensure_image(engine, image)
    elif spec.dockerfile:
        df = Path(spec.dockerfile)
        image = workspace_image_tag(spec.workspace_id, df)
        ensure_image(engine, image, dockerfile=df, context_dir=Path(spec.context_dir or df.parent))
    else:
        df = sandbox_dockerfile_path()
        image = sandbox_image_tag()
        if not spec.auto_build and not _image_exists(engine, image):
            raise RuntimeError(
                f"Default sandbox image {image} is not built yet. "
                "Build it in Settings → Containers or enable auto-build."
            )
        ensure_image(engine, image, dockerfile=df, context_dir=df.parent)

    # Resolve network argument.
    effective_mode = spec.network_mode
    if effective_mode == "isolated":
        net_arg = ensure_isolated_network(engine)
        if net_arg == "none":
            effective_mode = "none"
    elif effective_mode == "bridge":
        net_arg = "bridge"
    else:
        net_arg = "none"
        effective_mode = "none"

    host_wd = str(Path(working_dir).resolve())
    cname = f"ak-{session_id[:12]}"
    # Clean up any stale container with the exact same session name before starting.
    subprocess.run([engine, "rm", "-f", cname], capture_output=True, text=True, timeout=15)

    cmd: list[str] = [
        engine, "run", "-d",
        "--name", cname,
        "--init",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--network", net_arg,
        "--memory", spec.memory_limit,
        "--cpus", str(spec.cpu_limit),
        "--pids-limit", str(spec.pids_limit),
        "--label", MANAGED_LABEL,
        "--label", f"agent-knots.session={session_id}",
        "-w", CONTAINER_WORKDIR,
        "-e", f"HOME={CONTAINER_HOME}",
        "-v", f"{host_wd}:{CONTAINER_WORKDIR}",
    ]

    # Run as host UID:GID on POSIX so worktree files remain owned by the user.
    if hasattr(os, "getuid") and hasattr(os, "getgid"):
        cmd.extend(["--user", f"{os.getuid()}:{os.getgid()}"])

    # Mount linked git worktree metadata if needed.
    for src, dst in resolve_git_mounts(host_wd):
        cmd.extend(["-v", f"{src}:{dst}"])

    cmd.extend([image, "/bin/sh", "-c", f"mkdir -p {CONTAINER_HOME} && exec sleep infinity"])

    res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if res.returncode != 0:
        err = (res.stderr or res.stdout or "").strip()
        raise RuntimeError(f"Failed to start container ({engine}): {err}")

    cid = (res.stdout or "").strip().splitlines()[-1].strip()
    ip = "" if effective_mode == "none" else _inspect_container_ip(engine, cid)

    return ContainerHandle(
        engine=engine,
        container_id=cid,
        container_name=cname,
        image=image,
        network_mode=effective_mode,
        container_ip=ip,
        workspace_host_dir=host_wd,
        session_id=session_id,
        spec=spec,
    )


async def start_session_container(
    session_id: str,
    working_dir: str,
    spec: ContainerSpec,
) -> ContainerHandle:
    """Async wrapper to build/pull image if needed and start a hardened session container."""
    return await asyncio.to_thread(_start_container_sync, session_id, working_dir, spec)
