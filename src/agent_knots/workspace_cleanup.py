"""Removing the worktrees a deleted workspace leaves behind.

Writer sessions get worktrees under ~/.agent-knots/worktrees (see
gitutil.worktree_path). merged_cleanup only finds them through a task's
workspace, so once a workspace is deleted its checkouts would stay
forever. This removes them:

  - when a workspace is deleted (remove_for_workspace), and
  - on the merged-cleanup timer (sweep_orphans), for workspaces deleted
    before this existed, or whose cleanup was skipped.

Only folders under config.worktrees_dir() are touched; anything else is
the user's. The worktree goes even with uncommitted changes (the
workspace is gone, so nothing would ever pick that work up again), but
branches stay: their commits live in the repository, not the worktree.
A worktree a live session is on is left alone.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from agent_knots.gitutil import (
    current_branch,
    is_linked_worktree,
    list_worktrees,
    main_repo_of,
    remove_worktree,
    task_branch,
    worktree_path,
)

log = logging.getLogger(__name__)


def _root() -> Path:
    from agent_knots.config import worktrees_dir

    return worktrees_dir().resolve()


def _inside(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root)
    except OSError:
        return False


def _busy_branches(sessions: Iterable[Any]) -> set[str]:
    return {b for s in sessions if (b := getattr(s, "branch", None))}


def _remove_for_workspace(project: Any, sessions: list[Any]) -> list[str]:
    """Blocking half of remove_for_workspace."""
    from agent_knots.storage import project_store, task_store

    if not project.repository:
        return []
    repo = Path(project.repository)
    root = _root()
    busy = _busy_branches(sessions)
    removed: list[str] = []

    if (repo / ".git").exists():
        # Another workspace on the same repository shares its worktree
        # folder, so then only this workspace's task branches go.
        shared = any(
            p.id != project.id and p.repository
            and Path(p.repository).resolve() == repo.resolve()
            for p in project_store().list()
        )
        mine = {task_branch(t) for t in task_store().list(project=project.id)}
        for path, branch in list_worktrees(repo):
            if not _inside(path, root) or not is_linked_worktree(path):
                continue
            if branch in busy or (shared and branch not in mine):
                continue
            if remove_worktree(repo, path):
                removed.append(str(path))

    # Whatever is left in this repository's folder (the repository was
    # deleted, or git refused) is unreachable now unless shared.
    folder = worktree_path(root, repo, "x").parent
    if folder.is_dir() and not any(
        p.id != project.id and p.repository and worktree_path(root, Path(p.repository), "x").parent == folder
        for p in project_store().list()
    ):
        for leaf in folder.iterdir():
            if leaf.is_dir() and current_branch(leaf) not in busy:
                shutil.rmtree(leaf, ignore_errors=True)
                removed.append(str(leaf))
        try:
            folder.rmdir()
        except OSError:
            pass
    return removed


async def remove_for_workspace(project: Any, sessions: Iterable[Any]) -> list[str]:
    """Remove the worktrees of a workspace that is being deleted. Call it
    before the repository itself goes, so git can tidy its own records.
    Returns the paths removed. Never raises."""
    try:
        return await asyncio.to_thread(_remove_for_workspace, project, list(sessions))
    except Exception:
        log.exception("worktree cleanup failed for deleted workspace %s", project.id)
        return []


def _sweep_orphans(sessions: list[Any]) -> list[str]:
    """Blocking half of sweep_orphans."""
    from agent_knots.storage import project_store, task_store

    root = _root()
    if not root.is_dir():
        return []
    workspaces = {p.id for p in project_store().list()}
    orphaned = {
        task_branch(t) for t in task_store().list()
        if t.project and t.project not in workspaces
    }
    busy = _busy_branches(sessions)
    removed: list[str] = []
    for folder in root.iterdir():
        if not folder.is_dir():
            continue
        for leaf in folder.iterdir():
            if not leaf.is_dir() or not (leaf / ".git").exists():
                continue
            repo = main_repo_of(leaf)
            if repo is None or not repo.is_dir():
                # Its repository is gone: nothing can use this again.
                shutil.rmtree(leaf, ignore_errors=True)
                removed.append(str(leaf))
                continue
            branch = current_branch(leaf)
            if branch in orphaned and branch not in busy and remove_worktree(repo, leaf):
                removed.append(str(leaf))
        try:
            folder.rmdir()  # only succeeds once it's empty
        except OSError:
            pass
    return removed


async def sweep_orphans(sessions: Iterable[Any]) -> list[str]:
    """Remove worktrees left by workspaces deleted earlier: ones whose
    repository is gone, and ones on a branch of a task whose workspace
    no longer exists."""
    return await asyncio.to_thread(_sweep_orphans, list(sessions))
