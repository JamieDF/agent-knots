"""Removing a task's worktree, and optionally its branch, once its work
is merged.

Every writer session gets its own worktree under ~/.agent-knots/worktrees
(see gitutil.ensure_worktree). Before this, those folders stayed until
someone deleted the task's history entry from the wastebin, so a busy
workspace collected one full checkout per finished task.

A task counts as merged when:
  - it was merged locally from agent-knots (Task.merged_into is set), or
  - its pull request is merged, according to `gh pr view`, or
  - it's done and its branch is already contained in the base branch
    (locally or in origin/<base>), i.e. merged by hand.

Cleanup runs right after a local merge, and on a timer for the other
two cases (the server's lifespan starts sweep_loop). It never touches a
branch a live session is on, the user's own checkout, or a worktree with
uncommitted changes. Settings.merged_cleanup picks whether the branch
goes too ("worktree_and_branch", the default), only the worktree
("worktree"), or nothing ("keep").
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from agent_knots import settings
from agent_knots.gitutil import (
    branch_exists,
    is_ancestor,
    is_linked_worktree,
    pull_request_state,
    remove_merged_worktree,
    task_branch,
    worktree_for_branch,
)
from agent_knots.task.models import ProgressEntry, Task, TaskStatus

log = logging.getLogger(__name__)

# How often sweep_loop looks for merged pull requests. Each look is one
# `gh pr view` per task that still has a worktree. A look that fails
# (gh missing, logged out, network stalled) stops the rest of that
# sweep's lookups, so a bad network costs one short timeout per sweep,
# not one per task.
SWEEP_INTERVAL_SECONDS = 15 * 60
# The first sweep waits a little so it doesn't compete with startup.
FIRST_SWEEP_DELAY_SECONDS = 30


def _repo_for(task: Task) -> tuple[Path, str] | None:
    """(repository, base branch) for a task's workspace, or None when it
    has no git repository."""
    from agent_knots.storage import project_store

    if not task.project:
        return None
    proj = project_store().get(task.project)
    if proj is None or not proj.repository:
        return None
    repo = Path(proj.repository)
    if not (repo / ".git").exists():
        return None
    return repo, proj.default_branch or "main"


def _branch_in_use(branch: str, sessions: Iterable[Any]) -> bool:
    return any(getattr(s, "branch", None) == branch for s in sessions)


def _merged_by_hand(repo: Path, branch: str, base: str) -> bool:
    if is_ancestor(repo, branch, base):
        return True
    remote_base = f"origin/{base}"
    return is_ancestor(repo, branch, remote_base)


class _GhStatus:
    """Shared by one sweep: set once a `gh pr view` fails, after which
    the sweep stops asking gh until next time."""

    def __init__(self) -> None:
        self.failed = False


def _merge_evidence(
    task: Task, repo: Path, branch: str, base: str, gh: _GhStatus | None = None,
) -> str:
    """Why this task's branch counts as merged, or "" if it doesn't.
    Blocking (git, gh): call it off the event loop."""
    if task.merged_into and not task.merged_into.startswith("http"):
        return "merged"
    if task.pull_request_url:
        if gh is not None and gh.failed:
            return ""
        state = pull_request_state(repo, task.pull_request_url)
        if not state and gh is not None:
            gh.failed = True
        return "pull_request" if state == "MERGED" else ""
    if task.status == TaskStatus.DONE and branch_exists(repo, branch):
        if _merged_by_hand(repo, branch, base):
            return "by_hand"
    return ""


def _has_leftovers(repo: Path, branch: str, delete_branch: bool) -> bool:
    """Whether there's anything for cleanup to do: a linked worktree for
    the branch, or the branch itself when it's to be deleted."""
    where = worktree_for_branch(repo, branch)
    if where is not None and is_linked_worktree(where):
        return True
    return delete_branch and branch_exists(repo, branch)


def _describe(branch: str, worktree: str, branch_deleted: bool) -> str:
    parts = []
    if worktree:
        parts.append(f"worktree {worktree}")
    if branch_deleted:
        parts.append(f"branch {branch}")
    return "Removed " + " and ".join(parts) + " now that the work is merged."


def _cleanup_one(
    task: Task, mode: str, *, known_merged: bool = False, gh: _GhStatus | None = None,
) -> dict | None:
    """Blocking half of cleanup for one task. None when there's nothing
    to do; otherwise a dict saying what happened."""
    found = _repo_for(task)
    if found is None:
        return None
    repo, base = found
    branch = task_branch(task)
    delete_branch = mode == "worktree_and_branch"
    if not _has_leftovers(repo, branch, delete_branch):
        return None

    evidence = "merged" if known_merged else _merge_evidence(task, repo, branch, base, gh)
    if not evidence:
        return None

    result = remove_merged_worktree(repo, branch, delete_branch=delete_branch)
    return {
        "task_id": task.id,
        "branch": branch,
        "base": base,
        "evidence": evidence,
        "worktree_removed": result.worktree,
        "branch_deleted": result.branch_deleted,
        "skipped_reason": result.skipped_reason,
    }


def _record(task_id: str, outcome: dict) -> None:
    """Note what cleanup did on the task's progress log, and mark a task
    whose pull request merged as merged into its base."""
    from agent_knots.storage import task_store

    if not (outcome["worktree_removed"] or outcome["branch_deleted"]):
        return
    store = task_store()
    task = store.get(task_id)
    if task is None:
        return
    if outcome["evidence"] == "pull_request" and not task.merged_into:
        task.merged_into = outcome["base"]
        store.update(task)
    store.log_progress(task_id, ProgressEntry(
        status=task.status,
        entry=_describe(outcome["branch"], outcome["worktree_removed"], outcome["branch_deleted"]),
        caller="system",
    ))


async def cleanup_after_merge(task: Task, sessions: Iterable[Any]) -> dict | None:
    """Clean up straight after agent-knots merged this task's branch."""
    mode = settings.load().merged_cleanup
    if mode == "keep" or _branch_in_use(task_branch(task), sessions):
        return None
    outcome = await asyncio.to_thread(_cleanup_one, task, mode, known_merged=True)
    if outcome:
        _record(task.id, outcome)
    return outcome


async def sweep(sessions: Iterable[Any]) -> list[dict]:
    """Look through every task for merged work whose worktree (or branch)
    is still around, and clean it up. Returns what it did or skipped."""
    from agent_knots.storage import task_store

    mode = settings.load().merged_cleanup
    if mode == "keep":
        return []
    sessions = list(sessions)
    gh = _GhStatus()
    outcomes: list[dict] = []
    for task in task_store().list():
        if task.status == TaskStatus.ABANDONED:
            continue
        if _branch_in_use(task_branch(task), sessions):
            continue
        try:
            outcome = await asyncio.to_thread(_cleanup_one, task, mode, gh=gh)
        except Exception:
            log.exception("merged-worktree cleanup failed for task %s", task.id)
            continue
        if outcome:
            _record(task.id, outcome)
            outcomes.append(outcome)
    return outcomes


async def sweep_loop(session_manager: Any) -> None:
    """Run sweep() every SWEEP_INTERVAL_SECONDS until cancelled."""
    await asyncio.sleep(FIRST_SWEEP_DELAY_SECONDS)
    from agent_knots.workspace_cleanup import sweep_orphans

    while True:
        try:
            await sweep(session_manager.active)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("merged-worktree sweep failed")
        try:
            await sweep_orphans(session_manager.active)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("deleted-workspace worktree sweep failed")
        await asyncio.sleep(SWEEP_INTERVAL_SECONDS)
