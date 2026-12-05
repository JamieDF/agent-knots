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


def make_lead_tools(working_dir: str | None) -> list[Any]:
    """Read-only tools confined to the lead's folder, plus list_workspaces."""
    return [*make_repo_read_tools(working_dir), list_workspaces]


def make_repo_read_tools(working_dir: str | None) -> list[Any]:
    """read_file, list_dir, git_log and git_diff, confined to working_dir.
    For the lead, and for advisory sessions such as a reviewer, which share
    a writer's working tree and must not change it."""

    @_tool_dec(description="Read a file in the workspace (read-only). Returns numbered lines.")
    def read_file(path: str, start_line: int = 1, max_lines: int = 200) -> dict:
        """Read part of a file.

        Args:
            path: Path relative to the workspace root.
            start_line: First line to return (1-based).
            max_lines: How many lines (at most 400).

        Returns:
            The lines, with line numbers, and the file's total line count.
        """
        target = _confined(working_dir, path)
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

    @_tool_dec(description="List a directory in the workspace (read-only).")
    def list_dir(path: str = ".") -> dict:
        """List a directory.

        Args:
            path: Directory relative to the workspace root.

        Returns:
            Entries, directories marked with a trailing slash.
        """
        target = _confined(working_dir, path)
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

    @_tool_dec(description="Recent commits in the workspace's git repo (read-only).")
    def git_log(count: int = 15, branch: str = "") -> dict:
        """Show recent commits.

        Args:
            count: How many commits (at most 50).
            branch: A branch to show instead of the current one, e.g. an agent's branch.

        Returns:
            One line per commit.
        """
        if not working_dir:
            return {"error": "no workspace folder"}
        if branch.startswith("-"):
            # A model-supplied "--output=/some/file" would otherwise be read
            # as an option: git log --output writes anywhere.
            return {"error": "invalid branch name"}
        args = ["git", "log", "--oneline", "-n", str(min(max(count, 1), 50))]
        if branch:
            args += ["--end-of-options", branch]
        try:
            out = subprocess.run(args, cwd=working_dir, capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError) as exc:
            return {"error": str(exc)}
        if out.returncode != 0:
            return {"error": out.stderr.strip() or "not a git repository"}
        return {"commits": out.stdout.splitlines()}

    @_tool_dec(description=(
        "The changes on this branch (read-only): what it changed since it left the base "
        "branch, uncommitted edits included. Use it to review work."
    ))
    def git_diff(base: str = "", path: str = "", stat_only: bool = False) -> dict:
        """Show the branch's changes.

        Args:
            base: Branch to compare with. Default: main, or master if there's no main.
            path: Only changes under this path.
            stat_only: Just the list of changed files and line counts.

        Returns:
            The diff (cut off past about 60,000 characters), and the base used.
        """
        if not working_dir:
            return {"error": "no workspace folder"}

        def git(*args: str) -> subprocess.CompletedProcess:
            return subprocess.run(["git", *args], cwd=working_dir, capture_output=True,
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
                if _confined(working_dir, path) is None:
                    return {"error": "path is outside the workspace"}
                args += ["--", path]
            out = git(*args)
        except (OSError, subprocess.SubprocessError) as exc:
            return {"error": str(exc)}
        if out.returncode != 0:
            return {"error": out.stderr.strip() or "git diff failed"}
        text = out.stdout
        cut = len(text) > _MAX_DIFF
        return {"base": base, "diff": text[:_MAX_DIFF] or "(no changes)", "truncated": cut}

    return [read_file, list_dir, git_log, git_diff]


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
