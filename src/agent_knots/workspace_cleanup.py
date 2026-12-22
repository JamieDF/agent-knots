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
        if path.is_symlink():
            return False
        resolved = path.resolve()
        return resolved != root and resolved.is_relative_to(root)
    except OSError:
        return False


def _same_path(a: str | Path, b: Path) -> bool:
    try:
        return Path(a).resolve() == b.resolve()
    except OSError:
        return False


def _busy_branches(sessions: Iterable[Any]) -> set[str]:
    return {b for s in sessions if (b := getattr(s, "branch", None))}


def _busy_dirs(sessions: Iterable[Any]) -> set[Path]:
    out: set[Path] = set()
    for s in sessions:
        wd = getattr(s, "working_dir", None)
        if not wd:
            continue
        try:
            out.add(Path(wd).resolve())
        except OSError:
            continue
    return out


def _is_busy_dir(path: Path, busy_dirs: set[Path]) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        return True
    return any(d == resolved or d.is_relative_to(resolved) for d in busy_dirs)


def _linked_gitdir_missing(leaf: Path) -> bool:
    """True only when leaf/.git is a linked-worktree gitdir file whose
    target directory is genuinely gone from disk.

    Returns False for normal .git directories, symlinks, unreadable or
    unparseable files, or when the target still exists (so a transient
    git failure, timeout, or older git version never causes deletion).
    """
    dot_git = leaf / ".git"
    try:
        if dot_git.is_symlink() or not dot_git.is_file():
            return False
        lines = dot_git.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return False
    if not lines:
        return False
    first = lines[0].strip()
    if not first.startswith("gitdir:"):
        return False
    raw = first[len("gitdir:"):].strip()
    if not raw:
        return False
    gitdir = Path(raw)
    if not gitdir.is_absolute():
        gitdir = leaf / gitdir
    try:
        return not gitdir.exists()
    except OSError:
        return False


def _remove_for_workspace(project: Any, sessions: list[Any]) -> list[str]:
    """Blocking half of remove_for_workspace."""
    from agent_knots.storage import project_store, task_store

    if not project.repository:
        return []
    repo = Path(project.repository)
    root = _root()
    busy = _busy_branches(sessions)
    busy_dirs = _busy_dirs(sessions)
    removed: list[str] = []

    other_projects = [p for p in project_store().list() if p.id != project.id]
    try:
        repo_resolved = repo.resolve()
    except OSError:
        repo_resolved = repo
    shared_projects = [
        p for p in other_projects
        if p.repository and _same_path(p.repository, repo_resolved)
    ]
    shared = bool(shared_projects)
    repo_present = (repo / ".git").exists()

    if repo_present:
        # Another workspace on the same repository shares its worktree
        # folder, so then only branches owned solely by this workspace go.
        mine = {task_branch(t) for t in task_store().list(project=project.id)}
        others = (
            {
                task_branch(t)
                for p in shared_projects
                for t in task_store().list(project=p.id)
            }
            if shared
            else set()
        )
        for path, branch in list_worktrees(repo):
            if not _inside(path, root) or not is_linked_worktree(path):
                continue
            if branch in busy or _is_busy_dir(path, busy_dirs):
                continue
            if shared and (branch is None or branch not in mine or branch in others):
                continue
            if remove_worktree(repo, path):
                removed.append(str(path))

    # Whatever is left in this repository's folder (the repository was
    # deleted, or git refused) is unreachable now unless shared.
    folder = worktree_path(root, repo, "x").parent
    folder_shared = any(
        p.repository and _same_path(worktree_path(root, Path(p.repository), "x").parent, folder)
        for p in other_projects
    )
    if _inside(folder, root) and folder.is_dir() and not folder_shared:
        for leaf in folder.iterdir():
            if not _inside(leaf, root) or not leaf.is_dir():
                continue
            if _is_busy_dir(leaf, busy_dirs):
                continue
            branch = current_branch(leaf)
            if branch in busy:
                continue
            if repo_present and branch is None and not _linked_gitdir_missing(leaf):
                continue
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
    projects = project_store().list()
    workspaces = {p.id for p in projects}
    tasks = task_store().list()
    orphaned = {
        task_branch(t) for t in tasks
        if t.project and t.project not in workspaces
    }
    tasks_by_project: dict[str, set[str]] = {}
    for t in tasks:
        if t.project and t.project in workspaces:
            tasks_by_project.setdefault(t.project, set()).add(task_branch(t))
    active_branches_by_repo: dict[Path, set[str]] = {}
    for p in projects:
        if not p.repository:
            continue
        try:
            rp = Path(p.repository).resolve()
        except OSError:
            continue
        active_branches_by_repo.setdefault(rp, set()).update(tasks_by_project.get(p.id, set()))

    busy = _busy_branches(sessions)
    busy_dirs = _busy_dirs(sessions)
    removed: list[str] = []
    for folder in root.iterdir():
        if not _inside(folder, root) or not folder.is_dir():
            continue
        for leaf in folder.iterdir():
            if not _inside(leaf, root) or not leaf.is_dir() or not (leaf / ".git").exists():
                continue
            if _is_busy_dir(leaf, busy_dirs):
                continue
            repo = main_repo_of(leaf)
            if repo is None:
                if _linked_gitdir_missing(leaf):
                    # Its repository is genuinely gone: nothing can use this again.
                    shutil.rmtree(leaf, ignore_errors=True)
                    removed.append(str(leaf))
                else:
                    log.warning("skipping orphan check for %s: couldn't resolve main repo", leaf)
                continue
            if not repo.is_dir():
                shutil.rmtree(leaf, ignore_errors=True)
                removed.append(str(leaf))
                continue
            branch = current_branch(leaf)
            if branch is None or branch in busy or branch not in orphaned:
                continue
            try:
                repo_resolved = repo.resolve()
            except OSError:
                continue
            if branch in active_branches_by_repo.get(repo_resolved, set()):
                continue
            if remove_worktree(repo, leaf):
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
