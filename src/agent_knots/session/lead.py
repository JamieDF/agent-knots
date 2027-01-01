"""The lead: the agent you talk to.

One lead per workspace, plus a global lead for the "All workspaces" scope.
A lead is an ordinary session with role="lead" and three differences:

- It coordinates rather than edits. Its tools are restricted (via the
  session's allowed_tools) to reading the repo, managing tasks, and
  spawning and supervising subagents, which do the actual changes on
  their own branches. It works in the workspace's own folder but never
  branches or writes there.
- It's a conversation, not a run. If agent-knots goes down, recovery marks
  it dormant (session/persist.py) instead of ending it, and the next
  get_or_start_lead() for that workspace resumes it with the same id, its
  model-facing conversation (session_messages) and its visible transcript
  (session_events).
- It has a prompt that tells it how to work with the user and its
  subagents.

Stopping a lead explicitly ends it; the next request starts a fresh one.
"""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from strands.tools import tool as _tool_dec

LEAD_ROLE = "lead"

# Everything a lead may call. No shell, no editor: it can't change files.
LEAD_ALLOWED_TOOLS = frozenset({
    # looking around
    "read_file", "list_dir", "git_log", "git_diff", "list_workspaces", "think", "calculator",
    # tasks
    "create_task", "read_task", "list_tasks", "update_task", "update_task_status",
    "log_progress", "add_step", "mark_criterion_met",
    # scheduled routines
    "list_routines", "create_routine", "update_routine",
    # container runtime setup
    "inspect_container_setup", "configure_workspace_container",
    # subagents and the user
    "spawn_agent", "list_agents", "check_agent", "message_agent", "stop_agent", "ask_user",
    "propose_plan",
})

_MAX_LINES = 400
_MAX_ENTRIES = 200
_MAX_DIFF = 60_000


def lead_prompt(project_id: str | None) -> str:
    """The lead's built-in text for a workspace (None = the global lead),
    with any edit from Settings → Prompts. The session itself builds its
    full prompt through prompts.py from role="lead", so edits, custom
    instructions and AGENTS.md reach a running lead on its next turn."""
    from agent_knots.prompts import lead_text

    return lead_text(project_id)


# ── read-only tools ──────────────────────────────────────────────────────


def _confined(root: str | None, path: str) -> Path | None:
    if not root:
        return None
    base = Path(root).resolve()
    target = (base / path).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        return None
    return target


def make_lead_tools(
    working_dir: str | None,
    worktree_of: Callable[[str], str | dict] | None = None,
) -> list[Any]:
    """Read-only tools confined to the lead's folder, plus list_workspaces.
    With worktree_of (agent id or name -> its folder, or {"error": ...}),
    the tools also take `agent_id`, to read that agent's own working copy
    instead, uncommitted changes included. (Not `agent`: Strands fills a
    parameter of that name with the Agent itself and hides it from the
    model.)"""
    return [
        *make_repo_read_tools(working_dir, worktree_of),
        list_workspaces,
        list_routines,
        create_routine,
        update_routine,
        inspect_container_setup,
        configure_workspace_container,
    ]


def child_worktree(session_manager: Any, lead_id: str, agent: str) -> str | dict:
    """The working copy of one of the lead's agents, found by id or name:
    a running one, else one that has ended but whose folder is still there."""
    agent = agent.strip()
    wd = ""
    for s in session_manager.active:
        if s.parent_id == lead_id and agent in (s.id, s.name):
            wd = s.working_dir or ""
            break
    else:
        try:
            import json

            from agent_knots.config import db_path
            from agent_knots.storage.db import get_connection

            rows = get_connection(db_path()).execute(
                "SELECT id, data FROM sessions WHERE parent_id = ?", (lead_id,),
            ).fetchall()
        except Exception:
            rows = []
        for sid, raw in rows:
            try:
                meta = json.loads(raw)
            except ValueError:
                continue
            if agent in (sid, meta.get("name")):
                wd = meta.get("working_dir") or ""
                break
        else:
            return {"error": f"no agent {agent!r} of yours"}
    if not wd or not Path(wd).is_dir():
        return {"error": f"agent {agent!r} has no working copy (it may have been cleaned up)"}
    return wd


def _untracked(git: Callable[..., Any], path: str, stat_only: bool) -> str:
    """New files nobody has added yet, which git diff leaves out: without
    them a worker's new files stay invisible until it commits."""
    out = git("ls-files", "--others", "--exclude-standard", "-z", "--", *([path] if path else []))
    names = [n for n in out.stdout.split("\0") if n]
    if stat_only:
        return "".join(f" {n} (new, not added yet)\n" for n in names)
    return "".join(git("diff", "--no-index", "--patch", "--", "/dev/null", n).stdout for n in names)


def make_repo_read_tools(
    working_dir: str | None,
    worktree_of: Callable[[str], str | dict] | None = None,
) -> list[Any]:
    """read_file, list_dir, git_log and git_diff, confined to working_dir.
    For the lead, and for advisory sessions such as a reviewer, which share
    a writer's working tree and must not change it. With worktree_of (the
    lead's), each also takes `agent_id`: see make_lead_tools."""

    def root(agent: str) -> str | dict | None:
        if not agent:
            return working_dir
        if worktree_of is None:
            return {"error": "agent isn't available here"}
        return worktree_of(agent)

    def do_read_file(agent: str, path: str, start_line: int, max_lines: int) -> dict:
        wd = root(agent)
        if isinstance(wd, dict):
            return wd
        target = _confined(wd, path)
        if target is None:
            return {"error": "path is outside the workspace"}
        if not target.is_file():
            return {"error": f"no such file: {path}"}
        try:
            text = target.read_text(errors="replace")
        except OSError as exc:
            return {"error": str(exc)}
        all_lines = text.splitlines()
        start = max(start_line, 1)
        count = min(max(max_lines, 1), _MAX_LINES)
        chunk = all_lines[start - 1:start - 1 + count]
        return {
            "path": path,
            "total_lines": len(all_lines),
            "content": "\n".join(f"{start + i:>5}  {line}" for i, line in enumerate(chunk)),
        }

    def do_list_dir(agent: str, path: str) -> dict:
        wd = root(agent)
        if isinstance(wd, dict):
            return wd
        target = _confined(wd, path)
        if target is None:
            return {"error": "path is outside the workspace"}
        if not target.is_dir():
            return {"error": f"no such directory: {path}"}
        entries = sorted(
            (p.name + ("/" if p.is_dir() else "") for p in target.iterdir() if p.name != ".git"),
            key=lambda n: (not n.endswith("/"), n.lower()),
        )
        return {"path": path, "entries": entries[:_MAX_ENTRIES],
                "truncated": len(entries) > _MAX_ENTRIES}

    def do_git_log(agent: str, count: int, branch: str) -> dict:
        wd = root(agent)
        if isinstance(wd, dict):
            return wd
        if not wd:
            return {"error": "no workspace folder"}
        if branch.startswith("-"):
            # A model-supplied "--output=/some/file" would otherwise be read
            # as an option: git log --output writes anywhere.
            return {"error": "invalid branch name"}
        args = ["git", "log", "--oneline", "-n", str(min(max(count, 1), 50))]
        if branch:
            args += ["--end-of-options", branch]
        try:
            out = subprocess.run(args, cwd=wd, capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError) as exc:
            return {"error": str(exc)}
        if out.returncode != 0:
            return {"error": out.stderr.strip() or "not a git repository"}
        return {"commits": out.stdout.splitlines()}

    def do_git_diff(agent: str, base: str, path: str, stat_only: bool) -> dict:
        wd = root(agent)
        if isinstance(wd, dict):
            return wd
        if not wd:
            return {"error": "no workspace folder"}

        def git(*args: str) -> subprocess.CompletedProcess:
            return subprocess.run(["git", *args], cwd=wd, capture_output=True,
                                  text=True, timeout=20)

        if base.startswith("-"):
            return {"error": "invalid branch name"}
        try:
            if not base:
                base = next((b for b in ("main", "master")
                             if git("rev-parse", "--verify", "--quiet", b).returncode == 0), "")
                if not base:
                    return {"error": "no main or master branch; pass base"}
            mb = git("merge-base", "--end-of-options", base, "HEAD")
            if mb.returncode != 0:
                return {"error": mb.stderr.strip() or f"unknown base {base!r}"}
            args = ["diff", "--stat" if stat_only else "--patch", mb.stdout.strip()]
            if path:
                if _confined(wd, path) is None:
                    return {"error": "path is outside the workspace"}
                args += ["--", path]
            out = git(*args)
            text = out.stdout
            if out.returncode == 0:
                text += _untracked(git, path, stat_only)
        except (OSError, subprocess.SubprocessError) as exc:
            return {"error": str(exc)}
        if out.returncode != 0:
            return {"error": out.stderr.strip() or "git diff failed"}
        cut = len(text) > _MAX_DIFF
        return {"base": base, "diff": text[:_MAX_DIFF] or "(no changes)", "truncated": cut}

    read_desc = "Read a file in the workspace (read-only). Returns numbered lines."
    list_desc = "List a directory in the workspace (read-only)."
    log_desc = "Recent commits in the workspace's git repo (read-only)."
    diff_desc = (
        "The changes on this branch (read-only): what it changed since it left the base "
        "branch, uncommitted edits included. Use it to review work."
    )

    def plain() -> list[Any]:
        @_tool_dec(description=read_desc)
        def read_file(path: str, start_line: int = 1, max_lines: int = 200) -> dict:
            """Read part of a file.

            Args:
                path: Path relative to the workspace root.
                start_line: First line to return (1-based).
                max_lines: How many lines (at most 400).

            Returns:
                The lines, with line numbers, and the file's total line count.
            """
            return do_read_file("", path, start_line, max_lines)

        @_tool_dec(description=list_desc)
        def list_dir(path: str = ".") -> dict:
            """List a directory.

            Args:
                path: Directory relative to the workspace root.

            Returns:
                Entries, directories marked with a trailing slash.
            """
            return do_list_dir("", path)

        @_tool_dec(description=log_desc)
        def git_log(count: int = 15, branch: str = "") -> dict:
            """Show recent commits.

            Args:
                count: How many commits (at most 50).
                branch: A branch to show instead of the current one, e.g. an agent's branch.

            Returns:
                One line per commit.
            """
            return do_git_log("", count, branch)

        @_tool_dec(description=diff_desc)
        def git_diff(base: str = "", path: str = "", stat_only: bool = False) -> dict:
            """Show the branch's changes.

            Args:
                base: Branch to compare with. Default: main, or master if there's no main.
                path: Only changes under this path.
                stat_only: Just the list of changed files and line counts.

            Returns:
                The diff (cut off past about 60,000 characters), and the base used.
            """
            return do_git_diff("", base, path, stat_only)

        return [read_file, list_dir, git_log, git_diff]

    def with_agent() -> list[Any]:
        @_tool_dec(description=read_desc + " Pass agent_id to read an agent's own copy.")
        def read_file(
            path: str, start_line: int = 1, max_lines: int = 200, agent_id: str = "",
        ) -> dict:
            """Read part of a file.

            Args:
                path: Path relative to the workspace root.
                start_line: First line to return (1-based).
                max_lines: How many lines (at most 400).
                agent_id: One of your agents (id or name): look at its own working copy, its
                    uncommitted edits included, instead of the workspace folder.

            Returns:
                The lines, with line numbers, and the file's total line count.
            """
            return do_read_file(agent_id, path, start_line, max_lines)

        @_tool_dec(description=list_desc + " Pass agent_id to list an agent's own copy.")
        def list_dir(path: str = ".", agent_id: str = "") -> dict:
            """List a directory.

            Args:
                path: Directory relative to the workspace root.
                agent_id: One of your agents (id or name): look at its own working copy, its
                    uncommitted edits included, instead of the workspace folder.

            Returns:
                Entries, directories marked with a trailing slash.
            """
            return do_list_dir(agent_id, path)

        @_tool_dec(description=log_desc)
        def git_log(count: int = 15, branch: str = "", agent_id: str = "") -> dict:
            """Show recent commits.

            Args:
                count: How many commits (at most 50).
                branch: A branch to show instead of the current one, e.g. an agent's branch.
                agent_id: One of your agents (id or name): look at its own working copy, its
                    uncommitted edits included, instead of the workspace folder.

            Returns:
                One line per commit.
            """
            return do_git_log(agent_id, count, branch)

        @_tool_dec(description=diff_desc + (
            " The workspace folder only has committed work: pass agent_id to see what one of "
            "your agents has changed but not committed yet."
        ))
        def git_diff(
            base: str = "", path: str = "", stat_only: bool = False, agent_id: str = "",
        ) -> dict:
            """Show the branch's changes.

            Args:
                base: Branch to compare with. Default: main, or master if there's no main.
                path: Only changes under this path.
                stat_only: Just the list of changed files and line counts.
                agent_id: One of your agents (id or name): look at its own working copy, its
                    uncommitted edits included, instead of the workspace folder.

            Returns:
                The diff (cut off past about 60,000 characters), and the base used.
            """
            return do_git_diff(agent_id, base, path, stat_only)

        return [read_file, list_dir, git_log, git_diff]

    return plain() if worktree_of is None else with_agent()


@_tool_dec(description="List the user's workspaces.")
def list_workspaces() -> dict:
    """List workspaces.

    Returns:
        Each workspace's id, name and whether it has a git repository.
    """
    from agent_knots.storage import project_store

    out = []
    for p in project_store().list():
        if getattr(p, "archived", False):
            continue
        out.append({"id": p.id, "name": p.name, "has_repo": bool(p.repository)})
    return {"workspaces": out}


@_tool_dec(description="List scheduled routines (cron, one-shot, git-poll).")
def list_routines(project_id: str = "") -> dict:
    """List scheduled routines, optionally filtered by workspace ID.

    Args:
        project_id: Optional workspace ID to filter by. Empty returns all routines.

    Returns:
        List of routines with id, name, trigger, schedule, agent_mode, delivery, and status.
    """
    from agent_knots.scheduler.cron import describe_cron
    from agent_knots.storage import routine_store

    routines = routine_store().list(project_id=project_id.strip() or None)
    out = []
    for r in routines:
        if r.trigger_kind == "cron":
            schedule = f"{describe_cron(r.cron_expr)} ({r.cron_expr})"
        elif r.trigger_kind == "git_poll":
            schedule = f"git_poll every {r.poll_interval_minutes}m ({r.git_branch or 'default branch'})"
        else:
            schedule = "one-shot"
        out.append({
            "id": r.id,
            "name": r.name,
            "project_id": r.project_id,
            "enabled": r.enabled,
            "trigger_kind": r.trigger_kind,
            "schedule": schedule,
            "command": r.command,
            "agent_mode": r.agent_mode,
            "delivery": r.delivery,
            "last_status": r.last_status,
        })
    return {"routines": out}


@_tool_dec(description="Create a new scheduled routine (cron, one-shot, or git_poll).")
def create_routine(
    name: str,
    trigger_kind: str = "cron",
    cron_expr: str = "0 9 * * 1-5",
    run_at: float | None = None,
    poll_interval_minutes: int = 15,
    git_branch: str = "",
    git_remote: bool = False,
    command: str = "",
    agent_mode: str = "read_only",
    allowed_tools: list[str] | None = None,
    prompt: str = "",
    delivery: str = "lead",
    project_id: str = "",
    description: str = "",
    enabled: bool = True,
) -> dict:
    """Create and save a scheduled routine so it appears on the Routines screen.

    Args:
        name: Human-readable routine name.
        trigger_kind: One of "cron", "once", or "git_poll".
        cron_expr: Standard 5-field cron expression (used when trigger_kind="cron").
        run_at: Unix timestamp in seconds (required when trigger_kind="once").
        poll_interval_minutes: Minutes between checks when trigger_kind="git_poll".
        git_branch: Optional branch to watch for git_poll (empty = workspace default).
        git_remote: If True, poll remote origin via git ls-remote instead of local HEAD.
        command: Optional shell command to run before (or instead of) the agent step.
        agent_mode: "none" (command only), "read_only", "worktree", or "custom".
        allowed_tools: Tool names when agent_mode="custom".
        prompt: Prompt for the agent step (required unless agent_mode="none").
        delivery: Where results go — "lead", "memory", "both", or "log_only".
        project_id: Optional workspace ID (empty = global). Required for git_poll.
        description: Optional short description.
        enabled: Whether the routine starts enabled.

    Returns:
        Created routine summary or {"error": "..."} if validation fails.
    """
    from agent_knots.scheduler.cron import describe_cron
    from agent_knots.scheduler.models import Routine, new_routine_id
    from agent_knots.scheduler.store import validate_routine
    from agent_knots.storage import routine_store

    routine = Routine(
        id=new_routine_id(),
        name=name.strip(),
        description=description.strip(),
        project_id=project_id.strip(),
        enabled=enabled,
        trigger_kind=trigger_kind.strip() or "cron",
        cron_expr=cron_expr.strip() or "0 9 * * 1-5",
        run_at=run_at,
        poll_interval_minutes=max(1, int(poll_interval_minutes or 15)),
        git_branch=git_branch.strip(),
        git_remote=bool(git_remote),
        command=command.strip(),
        agent_mode=agent_mode.strip() or "read_only",
        allowed_tools=list(allowed_tools or []),
        prompt=prompt.strip(),
        delivery=delivery.strip() or "lead",
    )
    try:
        validate_routine(routine)
        saved = routine_store().create(routine)
    except ValueError as exc:
        return {"error": str(exc)}
    return {
        "id": saved.id,
        "name": saved.name,
        "project_id": saved.project_id,
        "trigger_kind": saved.trigger_kind,
        "schedule": describe_cron(saved.cron_expr) if saved.trigger_kind == "cron" else saved.trigger_kind,
        "agent_mode": saved.agent_mode,
        "delivery": saved.delivery,
        "enabled": saved.enabled,
        "next_run_at": saved.next_run_at,
    }


@_tool_dec(description="Update an existing scheduled routine (schedule, prompt, command, permissions, delivery, or enabled state).")
def update_routine(
    routine_id: str,
    enabled: bool | None = None,
    cron_expr: str | None = None,
    prompt: str | None = None,
    command: str | None = None,
    agent_mode: str | None = None,
    delivery: str | None = None,
) -> dict:
    """Update fields on an existing routine.

    Args:
        routine_id: Routine ID (e.g. "rt-...").
        enabled: Pause (False) or enable (True).
        cron_expr: Updated 5-field cron expression.
        prompt: Updated agent prompt.
        command: Updated optional shell command.
        agent_mode: Updated agent mode ("none", "read_only", "worktree", "custom").
        delivery: Updated delivery target ("lead", "memory", "both", "log_only").

    Returns:
        Updated routine summary or {"error": "..."}.
    """
    from agent_knots.scheduler.store import compute_next_run, validate_routine
    from agent_knots.storage import routine_store

    store = routine_store()
    existing = store.get(routine_id.strip())
    if existing is None:
        return {"error": f"Routine {routine_id!r} not found."}

    if enabled is not None:
        existing.enabled = enabled
    if cron_expr is not None:
        existing.cron_expr = cron_expr.strip()
    if prompt is not None:
        existing.prompt = prompt.strip()
    if command is not None:
        existing.command = command.strip()
    if agent_mode is not None:
        existing.agent_mode = agent_mode.strip()
    if delivery is not None:
        existing.delivery = delivery.strip()

    try:
        validate_routine(existing)
        existing.next_run_at = compute_next_run(existing)
        saved = store.save(existing)
    except ValueError as exc:
        return {"error": str(exc)}
    return {
        "id": saved.id,
        "name": saved.name,
        "enabled": saved.enabled,
        "trigger_kind": saved.trigger_kind,
        "agent_mode": saved.agent_mode,
        "delivery": saved.delivery,
        "next_run_at": saved.next_run_at,
    }


@_tool_dec(description="Inspect the host container engine (Docker/Podman), global container defaults, presets, and a workspace's current container configuration.")
def inspect_container_setup(project_id: str = "") -> dict:
    """Return host Docker/Podman availability and container config for a workspace.

    Args:
        project_id: Optional workspace ID to inspect its runtime/image/network overrides.

    Returns:
        Engine status, global container defaults, available presets, and workspace overrides.
    """
    from agent_knots import settings as settings_mod
    from agent_knots.container import (
        IMAGE_PRESETS,
        detect_engine,
        sandbox_image_tag,
    )
    from agent_knots.container import (
        load as load_container_settings,
    )
    from agent_knots.container.config import find_repo_dockerfile
    from agent_knots.storage import project_store

    cfg = load_container_settings()
    info = detect_engine(cfg.engine)
    out: dict[str, Any] = {
        "engine": info.to_dict(),
        "default_runtime": settings_mod.load().agent.runtime or "inprocess",
        "sandbox_image_tag": sandbox_image_tag(),
        "global_defaults": {
            "default_image": cfg.default_image,
            "network_mode": cfg.network_mode,
            "memory_limit": cfg.memory_limit,
            "cpu_limit": cfg.cpu_limit,
            "pids_limit": cfg.pids_limit,
        },
        "presets": [p["id"] or "agent-knots-sandbox" for p in IMAGE_PRESETS],
    }
    if project_id.strip():
        ws = project_store().get(project_id.strip())
        if ws is None:
            out["workspace_error"] = f"Workspace {project_id!r} not found"
        else:
            df = find_repo_dockerfile(ws.repository, ws.container_dockerfile)
            out["workspace"] = {
                "id": ws.id,
                "name": ws.name,
                "runtime": ws.runtime or "(global)",
                "container_image": ws.container_image,
                "container_dockerfile": ws.container_dockerfile,
                "detected_repo_dockerfile": str(df) if df else "",
                "container_network": ws.container_network or "(global)",
                "container_memory": ws.container_memory or "(global)",
                "container_cpus": ws.container_cpus,
            }
    return out


@_tool_dec(description="Configure a workspace's container runtime, image, Dockerfile path, network policy, and CPU/memory caps. Always confirm with the user before enabling 'bridge' network or changing a Dockerfile.")
def configure_workspace_container(
    project_id: str,
    runtime: str | None = None,
    container_image: str | None = None,
    container_dockerfile: str | None = None,
    container_network: str | None = None,
    container_memory: str | None = None,
    container_cpus: float | None = None,
) -> dict:
    """Update a workspace's container configuration.

    Args:
        project_id: Workspace ID.
        runtime: "container", "inprocess", or "" (inherit global).
        container_image: Image tag (e.g. "node:22-bookworm", "rust:1-bookworm", or "" for default/Dockerfile).
        container_dockerfile: Repo-relative Dockerfile path (e.g. ".agent-knots/Dockerfile").
        container_network: "isolated" (no internet, preview works), "bridge" (internet on), "none", or "" (global).
        container_memory: Memory cap like "4g" or "" (global).
        container_cpus: CPU cap like 4.0 or 0 (global).

    Returns:
        Updated workspace container settings, or {"error": "..."}.
    """
    from agent_knots.container.config import NETWORK_MODES
    from agent_knots.session.runtime import VALID_RUNTIMES
    from agent_knots.storage import project_store

    store = project_store()
    ws = store.get(project_id.strip())
    if ws is None:
        return {"error": f"Workspace {project_id!r} not found."}

    if runtime is not None:
        r = runtime.strip().lower()
        if r and r not in VALID_RUNTIMES:
            return {"error": f"Invalid runtime {runtime!r}; expected '', 'inprocess', or 'container'."}
        ws.runtime = r
    if container_image is not None:
        ws.container_image = container_image.strip()
    if container_dockerfile is not None:
        ws.container_dockerfile = container_dockerfile.strip()
    if container_network is not None:
        n = container_network.strip().lower()
        if n and n not in NETWORK_MODES:
            return {"error": f"Invalid container_network {container_network!r}; expected '', 'isolated', 'bridge', or 'none'."}
        ws.container_network = n
    if container_memory is not None:
        ws.container_memory = container_memory.strip()
    if container_cpus is not None:
        ws.container_cpus = max(0.0, float(container_cpus))

    store.update(ws)
    return {
        "id": ws.id,
        "name": ws.name,
        "runtime": ws.runtime or "(global)",
        "container_image": ws.container_image,
        "container_dockerfile": ws.container_dockerfile,
        "container_network": ws.container_network or "(global)",
        "container_memory": ws.container_memory or "(global)",
        "container_cpus": ws.container_cpus,
    }


# ── get or start ─────────────────────────────────────────────────────────


def _lock(session_manager: Any, project_id: str | None) -> asyncio.Lock:
    locks = session_manager.__dict__.setdefault("_lead_locks", {})
    return locks.setdefault(project_id or "", asyncio.Lock())


def live_lead(session_manager: Any, project_id: str | None) -> Any:
    return next(
        (s for s in session_manager.active
         if s.role == LEAD_ROLE and (s.project_id or None) == (project_id or None)),
        None,
    )


def _session_has_conversation(session: Any) -> bool:
    """True when the user or model has actually spoken in this lead session."""
    from agent_knots.events import EventType

    return any(
        e.type in (EventType.USER, EventType.MESSAGE) and (e.message or "").strip()
        for e in getattr(session, "_history", [])
    )


async def _shelve_or_discard(session_manager: Any, existing: Any) -> None:
    """Keep a non-empty lead as DORMANT so the user can resume it later;
    discard a completely blank one so switching doesn't litter History."""
    if _session_has_conversation(existing):
        await session_manager.park(existing.id)
        return
    await session_manager.stop(existing.id)
    from agent_knots.config import db_path
    from agent_knots.session.persist import delete_session
    from agent_knots.storage import wastebin_store

    delete_session(db_path(), existing.id)
    ws = wastebin_store()
    if ws.get(existing.id) is not None:
        ws.delete(existing.id)


async def get_or_start_lead(session_manager: Any, project_id: str | None) -> tuple[Any, str]:
    """The workspace's lead (None = global): already running, resumed from
    a dormant one, or started fresh. Returns (session, how) where how is
    "running", "resumed" or "started"."""
    async with _lock(session_manager, project_id):
        existing = live_lead(session_manager, project_id)
        if existing is not None:
            return existing, "running"

        from agent_knots.config import db_path
        from agent_knots.session.persist import find_lead, get_events, get_messages

        row = find_lead(db_path(), project_id)
        if row is not None:
            session = await session_manager.start(
                project_id=project_id,
                role=LEAD_ROLE,
                advisory=True,
                allowed_tools=sorted(LEAD_ALLOWED_TOOLS),
                resume_id=row["id"],
                resume_name=row["data"].get("name", ""),
                resume_messages=get_messages(db_path(), row["id"]) or [],
                resume_history=get_events(db_path(), row["id"]),
                resume_started_at=row.get("started_at"),
            )
            return session, "resumed"

        session = await session_manager.start(
            project_id=project_id,
            role=LEAD_ROLE,
            advisory=True,
            allowed_tools=sorted(LEAD_ALLOWED_TOOLS),
        )
        return session, "started"


async def start_new_lead(session_manager: Any, project_id: str | None) -> tuple[Any, str]:
    """Start a fresh lead conversation for project_id, shelving the
    previous conversation as DORMANT (if non-empty) so it can be resumed
    later."""
    async with _lock(session_manager, project_id):
        existing = live_lead(session_manager, project_id)
        if existing is not None:
            await _shelve_or_discard(session_manager, existing)

        session = await session_manager.start(
            project_id=project_id,
            role=LEAD_ROLE,
            advisory=True,
            allowed_tools=sorted(LEAD_ALLOWED_TOOLS),
        )
        return session, "started"


async def resume_lead(session_manager: Any, session_id: str) -> tuple[Any, str]:
    """Resume any saved lead session (dormant or previously ended) by id,
    shelving whichever lead is currently active in that scope."""
    from agent_knots.config import db_path
    from agent_knots.session.persist import get_events, get_messages, get_session_row
    from agent_knots.storage import session_recorder, wastebin_store

    session_recorder().flush()
    row = get_session_row(db_path(), session_id)
    if row is None or row["data"].get("role") != LEAD_ROLE:
        raise KeyError(f"Lead session {session_id!r} not found")

    project_id = row.get("project_id") or None
    async with _lock(session_manager, project_id):
        existing = live_lead(session_manager, project_id)
        if existing is not None and existing.id == session_id:
            return existing, "running"
        if existing is not None:
            await _shelve_or_discard(session_manager, existing)

        # Strip any prior "Session stopped." ended marker if this lead was
        # previously stopped, and clear any wastebin tombstone now that it's live
        # (without deleting session_messages/session_events).
        history = [
            evt for evt in get_events(db_path(), session_id)
            if evt.get("type") != "ended"
        ]
        messages = get_messages(db_path(), row["id"]) or []
        wastebin_store().drop_record(session_id)

        session = await session_manager.start(
            project_id=project_id,
            role=LEAD_ROLE,
            advisory=True,
            allowed_tools=sorted(LEAD_ALLOWED_TOOLS),
            resume_id=row["id"],
            resume_name=row["data"].get("name", ""),
            resume_messages=messages,
            resume_history=history,
            resume_started_at=row.get("started_at"),
        )
        return session, "resumed"


async def delete_lead_session(session_manager: Any, session_id: str) -> bool:
    """Permanently delete a lead session (live, dormant, or ended)."""
    from agent_knots.config import db_path
    from agent_knots.session.persist import delete_session, get_session_row
    from agent_knots.storage import session_recorder, wastebin_store

    session_recorder().flush()
    live = session_manager.get(session_id)
    row = get_session_row(db_path(), session_id)
    if live is None and (row is None or row["data"].get("role") != LEAD_ROLE):
        return False
    if live is not None and live.role != LEAD_ROLE:
        return False

    if live is not None:
        await session_manager.stop(session_id)
    ws = wastebin_store()
    if ws.get(session_id) is not None:
        ws.delete(session_id)
    delete_session(db_path(), session_id)
    return True
