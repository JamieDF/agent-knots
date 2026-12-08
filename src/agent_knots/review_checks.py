"""run_check: lets a reviewer run tests in the working tree it shares with
the task's writer, without being able to change the writer's work.

A reviewer (an advisory session, see Session.advisory) reads the writer's
own working tree. It has no shell, because a shell there could edit the
work it is reviewing. Without one it can't run the tests, so it had to
trust the writer's last run.

run_check runs one command in that tree, in place, so the project's own
virtualenv, node_modules and build caches work as they do for the
writer. Around the command it keeps the writer's work safe:

- Before: every file git doesn't ignore that differs from HEAD (changed,
  staged or new) is copied aside, with git's index, and HEAD is noted.
- After: HEAD goes back first (a command that commits, or checks out
  another branch, would otherwise leave the writer on a different
  commit; its commits stay reachable in the reflog). Then the index (a
  command that runs `git add`, as lint-staged hooks do, would otherwise
  make a checkout restore its own change). Then any of those files the command changed or removed is put
  back; any tracked file it changed is checked out again; any new file
  it made that git doesn't ignore is removed. Content and the exec bit
  both count as a change. Ignored files (caches, coverage, build output)
  are left as they are, since that's what a test run normally writes.
- Anything the command left running in the background is stopped before
  the tree is checked, so it can't write afterwards.
- One check at a time per tree: a second waits, so it can't back up the
  first one's half-done changes as if they were the writer's work.
- It refuses to start while the writer is busy, and if the writer starts
  a turn while the check runs, nothing is put back over it: the reviewer
  is told which files the command changed instead. Only a gap of a few
  milliseconds between that last look and the restore is left.

Like the shell tool, this bounds what the command leaves behind in the
tree, not what it can do while it runs: it is not a security boundary
(see sandbox_tools.py).
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from strands.tools import tool as _tool_dec

# Files git doesn't ignore that differ from HEAD are backed up before a
# check. Past this much, the check is refused rather than copying a huge
# tree on every call.
MAX_BACKUP_BYTES = 200 << 20


# One check at a time per tree (real path -> lock).
_tree_locks: dict[str, threading.Lock] = {}
_tree_locks_guard = threading.Lock()


def _tree_lock(wd: str) -> threading.Lock:
    key = os.path.realpath(wd)
    with _tree_locks_guard:
        return _tree_locks.setdefault(key, threading.Lock())


# Test runs write these even in repos that forgot to ignore them. A new
# one is left in place and not reported, like an ignored file: removing it
# only makes noise ("put back 14 files") that reads as if the work changed.
CACHE_DIRS = frozenset({"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
                        ".hypothesis"})
CACHE_FILES = frozenset({".coverage"})


def _is_cache(rel: str) -> bool:
    parts = Path(rel).parts
    return bool(parts) and (parts[-1] in CACHE_FILES or any(p in CACHE_DIRS for p in parts[:-1]))


class CheckError(RuntimeError):
    """The check couldn't be run safely."""


def _git(wd: str, *args: str, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=wd, capture_output=True, timeout=timeout)


def _dirty(wd: str) -> list[str]:
    """Paths git doesn't ignore that differ from HEAD, or are new."""
    out = _git(wd, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    if out.returncode != 0:
        raise CheckError(out.stderr.decode(errors="replace").strip() or "git status failed")
    paths: list[str] = []
    parts = out.stdout.decode(errors="surrogateescape").split("\0")
    i = 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if len(entry) < 4:
            continue
        code, path = entry[:2], entry[3:]
        paths.append(path)
        if "R" in code or "C" in code:
            # A rename or copy is followed by its original path.
            if i < len(parts) and parts[i]:
                paths.append(parts[i])
            i += 1
    return paths


def _digest(path: Path) -> str | None:
    """A file's content hash, its link target for a symlink, None if gone."""
    try:
        if path.is_symlink():
            return "link:" + os.readlink(path)
        if not path.is_file():
            return None
        # git tracks the exec bit, so a chmod +x is a change too.
        h = hashlib.sha256(b"x" if path.stat().st_mode & 0o111 else b"-")
        with path.open("rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        return h.hexdigest()
    except OSError:
        return None


class _Guard:
    """The writer's work as it was before a check, and the means to put it back."""

    def __init__(self, wd: str) -> None:
        self.wd = wd
        top = _git(wd, "rev-parse", "--show-toplevel")
        if top.returncode != 0:
            raise CheckError("run_check needs a git working tree, so it can put back "
                             "anything the command changes")
        self.root = Path(top.stdout.decode().strip())
        head = _git(wd, "rev-parse", "HEAD")
        self.head = head.stdout.decode().strip() if head.returncode == 0 else ""
        sym = _git(wd, "symbolic-ref", "-q", "HEAD")
        # "" when HEAD is detached.
        self.branch = sym.stdout.decode().strip() if sym.returncode == 0 else ""
        self.before: dict[str, str | None] = {}
        self.backup = Path(tempfile.mkdtemp(prefix="agent-knots-check-"))
        total = 0
        try:
            idx = _git(wd, "rev-parse", "--git-path", "index")
            self.index = ((Path(wd) / idx.stdout.decode().strip()).resolve()
                          if idx.returncode == 0 else None)
            self.index_copy = self.backup.parent / (self.backup.name + ".index")
            if self.index is not None and self.index.is_file():
                shutil.copy2(self.index, self.index_copy)
            for rel in _dirty(str(self.root)):
                src = self.root / rel
                self.before[rel] = _digest(src)
                if self.before[rel] is None or src.is_dir():
                    continue
                total += 0 if src.is_symlink() else src.stat().st_size
                if total > MAX_BACKUP_BYTES:
                    raise CheckError(
                        "the writer has over 200 MB of uncommitted changes; run_check "
                        "won't copy that much aside")
                dst = self.backup / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst, follow_symlinks=False)
        except BaseException:
            self.close()
            raise

    def changed(self) -> list[str]:
        """What the command changed, without putting anything back."""
        after = set(_dirty(str(self.root)))
        return sorted(rel for rel in set(self.before) | after
                      if (rel in self.before and _digest(self.root / rel) != self.before[rel])
                      or (rel not in self.before and not _is_cache(rel)))

    def _restore_index(self) -> bool:
        if self.index is None:
            return False
        if self.index_copy.is_file():
            if _digest(self.index) == _digest(self.index_copy):
                return False
            shutil.copy2(self.index_copy, self.index)
            return True
        if self.index.exists():
            # There was no index before (a repo with nothing added yet).
            self.index.unlink()
            return True
        return False

    def _restore_head(self) -> bool:
        """Put HEAD (and the writer's branch) back where they were."""
        if not self.head:
            return False
        root = str(self.root)
        sym = _git(root, "symbolic-ref", "-q", "HEAD")
        branch_now = sym.stdout.decode().strip() if sym.returncode == 0 else ""
        moved = False
        if self.branch:
            if branch_now != self.branch:
                _git(root, "symbolic-ref", "HEAD", self.branch)
                moved = True
            tip = _git(root, "rev-parse", "-q", "--verify", self.branch).stdout.decode().strip()
            if tip != self.head:
                _git(root, "update-ref", "-m", "run_check: put back", self.branch, self.head)
                moved = True
        else:
            now = _git(root, "rev-parse", "HEAD").stdout.decode().strip()
            if branch_now or now != self.head:
                # --no-deref detaches HEAD again if the command checked out a branch.
                _git(root, "update-ref", "--no-deref", "-m", "run_check: put back", "HEAD",
                     self.head)
                moved = True
        return moved

    def restore(self) -> list[str]:
        """Put the writer's work back. Returns what had to be put back."""
        put_back: list[str] = []
        if self._restore_head():
            put_back.append("(HEAD: the command committed or switched branch)")
        if self._restore_index():
            put_back.append("(git's staging area)")
        after = _dirty(str(self.root))
        for rel in sorted(set(self.before) | set(after)):
            path = self.root / rel
            if rel in self.before:
                was = self.before[rel]
                if _digest(path) == was:
                    continue
                saved = self.backup / rel
                if was is None:
                    # It was deleted before the check: delete it again.
                    if path.is_symlink() or path.is_file():
                        path.unlink()
                elif saved.exists() or saved.is_symlink():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    if path.is_symlink() or path.is_file():
                        path.unlink()
                    shutil.copy2(saved, path, follow_symlinks=False)
                else:
                    continue
                put_back.append(rel)
                continue
            # Clean before the check: a tracked file goes back to what git
            # has; a new file the command made is removed, unless it's a
            # test cache.
            tracked = _git(str(self.root), "ls-files", "--error-unmatch", "--", rel).returncode == 0
            if not tracked and _is_cache(rel):
                continue
            if tracked:
                _git(str(self.root), "checkout", "--", rel)
            elif path.is_symlink() or path.is_file():
                path.unlink()
                _prune_empty(path.parent, self.root)
            put_back.append(rel)
        return put_back

    def close(self) -> None:
        shutil.rmtree(self.backup, ignore_errors=True)
        copy = getattr(self, "index_copy", None)
        if copy is not None and copy.exists():
            copy.unlink()


def _prune_empty(directory: Path, root: Path) -> None:
    while directory != root and root in directory.parents:
        try:
            directory.rmdir()
        except OSError:
            return
        directory = directory.parent


def run_guarded(
    command: str, working_dir: str, *, timeout: int, max_output: int | None = None,
    env: dict[str, str] | None = None, writer_busy: Callable[[], bool] = lambda: False,
) -> dict[str, Any]:
    """Run command in working_dir and put back any change it makes to work
    git doesn't ignore. See the module docstring."""
    with _tree_lock(working_dir):
        return _run_guarded(command, working_dir, timeout=timeout, max_output=max_output,
                            env=env, writer_busy=writer_busy)


def _run_guarded(
    command: str, working_dir: str, *, timeout: int, max_output: int | None,
    env: dict[str, str] | None, writer_busy: Callable[[], bool],
) -> dict[str, Any]:
    from agent_knots.sandbox_tools import run_confined

    try:
        guard = _Guard(working_dir)
    except CheckError as exc:
        return {"error": str(exc)}
    except (OSError, subprocess.SubprocessError) as exc:
        return {"error": f"couldn't prepare the check: {exc}"}
    try:
        result = run_confined(command, cwd=working_dir, timeout=timeout,
                              max_output=max_output, env=env, kill_leftovers=True)
        put_back: list[str] = []
        try:
            if writer_busy():
                # The writer started a turn while the check ran: what changed
                # may be its own new edits, which a restore would destroy.
                left = guard.changed()
                now = _git(str(guard.root), "rev-parse", "HEAD").stdout.decode().strip()
                if guard.head and now != guard.head:
                    left.insert(0, "HEAD (now at a different commit)")
                if left:
                    shown = ", ".join(left[:10]) + (f" and {len(left) - 10} more"
                                                    if len(left) > 10 else "")
                    result["warning"] = (
                        "The writer started working during the check, so nothing was put "
                        f"back. These files changed while it ran (by the command or by the "
                        f"writer): {shown}. Tell the user if the command may have changed "
                        "them.")
            else:
                put_back = guard.restore()
        except (OSError, subprocess.SubprocessError, CheckError) as exc:
            result["warning"] = f"Couldn't check the tree afterwards: {exc}"
        if put_back:
            shown = ", ".join(put_back[:10]) + (f" and {len(put_back) - 10} more"
                                                 if len(put_back) > 10 else "")
            result["put_back"] = (
                f"The command changed {len(put_back)} file(s) in the writer's tree; they were "
                f"put back as they were: {shown}. Results that depended on those changes "
                "may not hold.")
        return result
    finally:
        guard.close()


def make_run_check_tool(
    working_dir: str, session_id: str = "",
    writer_busy: Callable[[], bool] = lambda: False,
    env_provider: Callable[[], dict[str, str]] | None = None,
) -> Any:
    """The run_check tool for an advisory session sharing working_dir."""

    @_tool_dec(description=(
        "Run a check, such as the test suite, a type check or a linter, in the working tree "
        "you're reviewing, to see for yourself whether it passes. Anything the command "
        "changes in files git tracks or would track is put back afterwards, so this can't "
        "change the work; use it to check, not to fix. Caches and other files git ignores "
        "are left. It won't run while the writer is busy. Long output is cut to its start "
        "and end; the cut note names a ref for read_output."
    ))
    def run_check(command: str, timeout_seconds: int = 0) -> dict:
        """Run one check command in the shared working tree.

        Args:
            command: The command, e.g. "uv run pytest -q tests/test_api.py" or "npm test".
            timeout_seconds: Seconds to allow it, for a long suite. 0 = the default.
                Capped at the allowed maximum (Settings → Runs).

        Returns:
            stdout, stderr and exit_code, plus put_back if the command changed files.
        """
        from agent_knots import runs
        from agent_knots.sandbox_tools import _policy_refusal, cap_streams, resolve_timeout

        refusal = _policy_refusal(command)
        if refusal:
            return {"stdout": "", "stderr": refusal, "exit_code": 1, "error": refusal}
        if writer_busy():
            return {"error": "The writer is working in this tree right now. Wait until it's "
                             "idle and try again, or review from its last run."}
        rs = runs.load()
        timeout, note = resolve_timeout(timeout_seconds, rs)
        env = env_provider() if env_provider else None
        result = run_guarded(command, working_dir, timeout=timeout, env=env,
                             writer_busy=writer_busy)
        if note:
            result["note"] = note
        return cap_streams(result, rs.tool_output_chars, session_id)

    return run_check
