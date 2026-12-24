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
  staged or new) is copied aside, with git's index, HEAD, refs, stash
  reflog and info/exclude noted.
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
- Checks and writer turns in a repository share a lock. A check refuses
  to start while the writer is active; a writer arriving during a check
  waits until its snapshot has been restored.

Like the shell tool, this bounds what the command leaves behind in the
tree, not what it can do while it runs: it is not a security boundary
(see sandbox_tools.py).
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import os
import shutil
import stat
import subprocess
import tempfile
import threading
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from strands.tools import tool as _tool_dec

# Files git doesn't ignore that differ from HEAD are backed up before a
# check. Past this much, the check is refused rather than copying a huge
# tree on every call.
MAX_BACKUP_BYTES = 200 << 20


# Writers in separate worktrees share a read lock; checks take the write lock
# because they restore repository-wide refs.
_tree_locks: dict[str, threading.Lock] = {}
_repo_locks: dict[str, _RepoLock] = {}
_tree_locks_guard = threading.Lock()


class _RepoLock:
    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._readers = 0
        self._writer = False
        self._waiting_writers = 0

    def try_read(self) -> bool:
        with self._condition:
            if self._writer or self._waiting_writers:
                return False
            self._readers += 1
            return True

    def release_read(self) -> None:
        with self._condition:
            self._readers -= 1
            if not self._readers:
                self._condition.notify_all()

    def acquire_write(self) -> None:
        with self._condition:
            self._waiting_writers += 1
            try:
                while self._writer or self._readers:
                    self._condition.wait()
                self._writer = True
            finally:
                self._waiting_writers -= 1

    def release_write(self) -> None:
        with self._condition:
            self._writer = False
            self._condition.notify_all()


def _repo_key(wd: str) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", wd, "rev-parse", "--git-common-dir"],
            capture_output=True, timeout=5,
        )
        if result.returncode == 0:
            common = Path(result.stdout.decode().strip())
            if not common.is_absolute():
                common = Path(wd) / common
            return os.path.realpath(common)
    except (OSError, subprocess.SubprocessError):
        pass
    return os.path.realpath(wd)


def _tree_lock(wd: str) -> threading.Lock:
    key = os.path.realpath(wd)
    with _tree_locks_guard:
        return _tree_locks.setdefault(key, threading.Lock())


def _repo_lock(wd: str) -> _RepoLock:
    key = _repo_key(wd)
    with _tree_locks_guard:
        return _repo_locks.setdefault(key, _RepoLock())


@asynccontextmanager
async def writer_tree_turn(working_dir: str):
    """Keep checks from restoring over concurrent writer changes."""
    repo_lock = _repo_lock(working_dir)
    tree_lock = _tree_lock(working_dir)
    repo_acquired = False
    tree_acquired = False
    try:
        while not repo_lock.try_read():
            await asyncio.sleep(0.01)
        repo_acquired = True
        while not tree_lock.acquire(blocking=False):
            await asyncio.sleep(0.01)
        tree_acquired = True
        yield
    finally:
        if tree_acquired:
            tree_lock.release()
        if repo_acquired:
            repo_lock.release_read()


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


def _dir_flags() -> int:
    return os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)


def _open_parent(root: Path, rel: str, *, create: bool) -> int | None:
    relative = Path(rel)
    if relative.is_absolute() or not relative.parts or any(
        p in ("", ".", "..") for p in relative.parts
    ):
        raise CheckError(f"unsafe path from git status: {rel!r}")
    fd = os.open(root, _dir_flags())
    try:
        for part in relative.parts[:-1]:
            try:
                child = os.open(part, _dir_flags(), dir_fd=fd)
            except OSError as exc:
                if exc.errno not in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
                    raise
                if not create:
                    os.close(fd)
                    return None
                _remove_entry(fd, part)
                os.mkdir(part, dir_fd=fd)
                child = os.open(part, _dir_flags(), dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _remove_entry(parent_fd: int, name: str) -> None:
    try:
        info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    if stat.S_ISDIR(info.st_mode):
        child_fd = os.open(name, _dir_flags(), dir_fd=parent_fd)
        try:
            for child in os.listdir(child_fd):
                _remove_entry(child_fd, child)
        finally:
            os.close(child_fd)
        os.rmdir(name, dir_fd=parent_fd)
    else:
        os.unlink(name, dir_fd=parent_fd)


def _remove_tree_path(root: Path, rel: str) -> None:
    parent_fd = _open_parent(root, rel, create=False)
    if parent_fd is None:
        return
    try:
        _remove_entry(parent_fd, Path(rel).parts[-1])
    finally:
        os.close(parent_fd)


def _restore_file(root: Path, rel: str, saved: Path) -> None:
    parent_fd = _open_parent(root, rel, create=True)
    if parent_fd is None:
        raise CheckError(f"couldn't create parent for {rel}")
    name = Path(rel).parts[-1]
    try:
        _remove_entry(parent_fd, name)
        info = saved.lstat()
        if stat.S_ISLNK(info.st_mode):
            os.symlink(os.readlink(saved), name, dir_fd=parent_fd)
            return
        fd = os.open(
            name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            stat.S_IMODE(info.st_mode), dir_fd=parent_fd,
        )
        try:
            with saved.open("rb") as source, os.fdopen(fd, "wb") as target:
                fd = -1
                shutil.copyfileobj(source, target)
                os.fchmod(target.fileno(), stat.S_IMODE(info.st_mode))
        finally:
            if fd >= 0:
                os.close(fd)
    finally:
        os.close(parent_fd)


def _git_checked(wd: str, *args: str) -> subprocess.CompletedProcess:
    result = _git(wd, *args)
    if result.returncode != 0:
        raise CheckError(result.stderr.decode(errors="replace").strip() or
                         f"git {' '.join(args)} failed")
    return result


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


def _git_path(wd: str, name: str) -> Path:
    result = _git_checked(wd, "rev-parse", "--git-path", name)
    path = Path(result.stdout.decode().strip())
    return path if path.is_absolute() else (Path(wd) / path)


def _anchor_git_path(path: Path, anchors: tuple[Path, ...]) -> tuple[Path, str]:
    try:
        resolved = path.parent.resolve() / path.name
    except (OSError, RuntimeError) as exc:
        raise CheckError(f"couldn't resolve Git metadata path {path}: {exc}") from exc
    for anchor in anchors:
        try:
            relative = resolved.relative_to(anchor)
        except ValueError:
            continue
        if relative.parts:
            return anchor, relative.as_posix()
    raise CheckError(f"Git metadata path is outside the repository: {path}")


def _digest_at(parent_fd: int, name: str) -> str | None:
    try:
        info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode):
        return "link:" + os.readlink(name, dir_fd=parent_fd)
    if not stat.S_ISREG(info.st_mode):
        return "directory" if stat.S_ISDIR(info.st_mode) else "other"
    fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=parent_fd)
    try:
        digest = hashlib.sha256(b"x" if info.st_mode & 0o111 else b"-")
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            for block in iter(lambda: stream.read(1 << 20), b""):
                digest.update(block)
        return digest.hexdigest()
    finally:
        if fd >= 0:
            os.close(fd)


def _snapshot_metadata(root: Path, rel: str, backup: Path) -> bool:
    parent_fd = _open_parent(root, rel, create=False)
    if parent_fd is None:
        return False
    name = Path(rel).parts[-1]
    try:
        info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        if stat.S_ISLNK(info.st_mode):
            os.symlink(os.readlink(name, dir_fd=parent_fd), backup)
            return True
        if not stat.S_ISREG(info.st_mode):
            raise CheckError(f"unexpected non-file Git metadata at {root / rel}")
        fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=parent_fd)
        try:
            with os.fdopen(fd, "rb") as source, backup.open("wb") as target:
                fd = -1
                shutil.copyfileobj(source, target)
            os.chmod(backup, stat.S_IMODE(info.st_mode))
        finally:
            if fd >= 0:
                os.close(fd)
        return True
    except FileNotFoundError:
        return False
    finally:
        os.close(parent_fd)


def _restore_metadata_file(root: Path, rel: str, backup: Path, existed: bool) -> bool:
    parent_fd = _open_parent(root, rel, create=False)
    current: str | None = None
    if parent_fd is not None:
        try:
            current = _digest_at(parent_fd, Path(rel).parts[-1])
        finally:
            os.close(parent_fd)
    saved = _digest(backup) if existed else None
    if current == saved:
        return False
    if existed:
        _restore_file(root, rel, backup)
    else:
        _remove_tree_path(root, rel)
    return True


def _refs(wd: str) -> dict[str, str]:
    result = _git_checked(wd, "for-each-ref", "--format=%(refname) %(objectname)")
    out: dict[str, str] = {}
    for line in result.stdout.decode().splitlines():
        ref, sep, oid = line.partition(" ")
        if sep:
            out[ref] = oid
    return out


class _Guard:
    """The writer's work as it was before a check, and the means to put it back."""

    def __init__(self, wd: str) -> None:
        self.wd = wd
        top = _git(wd, "rev-parse", "--show-toplevel")
        if top.returncode != 0:
            raise CheckError("run_check needs a git working tree, so it can put back "
                             "anything the command changes")
        self.root = Path(top.stdout.decode().strip()).resolve()
        head = _git(wd, "rev-parse", "HEAD")
        self.head = head.stdout.decode().strip() if head.returncode == 0 else ""
        sym = _git(wd, "symbolic-ref", "-q", "HEAD")
        # "" when HEAD is detached.
        self.branch = sym.stdout.decode().strip() if sym.returncode == 0 else ""
        self.refs_before = _refs(str(self.root))
        git_dir = Path(_git_checked(str(self.root), "rev-parse", "--absolute-git-dir")
                       .stdout.decode().strip()).resolve()
        common_dir_raw = Path(_git_checked(str(self.root), "rev-parse", "--git-common-dir")
                              .stdout.decode().strip())
        common_dir = (
            common_dir_raw if common_dir_raw.is_absolute()
            else (self.root / common_dir_raw)
        ).resolve()
        anchors = tuple(dict.fromkeys((git_dir, common_dir)))
        self.before: dict[str, str | None] = {}
        self.backup = Path(tempfile.mkdtemp(prefix="agent-knots-check-"))
        total = 0
        try:
            self.index_root, self.index_rel = _anchor_git_path(
                _git_path(str(self.root), "index"), anchors,
            )
            self.head_root, self.head_rel = _anchor_git_path(
                _git_path(str(self.root), "HEAD"), anchors,
            )
            self.exclude_root, self.exclude_rel = _anchor_git_path(
                _git_path(str(self.root), "info/exclude"), anchors,
            )
            self.stash_log_root, self.stash_log_rel = _anchor_git_path(
                _git_path(str(self.root), "logs/refs/stash"), anchors,
            )
            self.index_copy = self.backup / "index"
            self.head_copy = self.backup / "HEAD"
            self.exclude_copy = self.backup / "exclude"
            self.stash_log_copy = self.backup / "stash-log"
            self.index_existed = _snapshot_metadata(
                self.index_root, self.index_rel, self.index_copy,
            )
            self.head_existed = _snapshot_metadata(
                self.head_root, self.head_rel, self.head_copy,
            )
            self.exclude_existed = _snapshot_metadata(
                self.exclude_root, self.exclude_rel, self.exclude_copy,
            )
            self.stash_log_existed = _snapshot_metadata(
                self.stash_log_root, self.stash_log_rel, self.stash_log_copy,
            )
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
        return _restore_metadata_file(
            self.index_root, self.index_rel, self.index_copy, self.index_existed,
        )

    def _restore_head(self) -> bool:
        """Restore HEAD as bytes, including an unborn symbolic HEAD."""
        return _restore_metadata_file(
            self.head_root, self.head_rel, self.head_copy, self.head_existed,
        )

    def _restore_refs(self) -> bool:
        after = _refs(str(self.root))
        changed = after != self.refs_before
        for ref in sorted(after.keys() - self.refs_before.keys(), key=len, reverse=True):
            _git_checked(str(self.root), "update-ref", "-d", ref)
        for ref, oid in self.refs_before.items():
            if after.get(ref) != oid:
                _git_checked(str(self.root), "update-ref", "-m", "run_check: put back", ref, oid)
        return changed

    def restore(self) -> list[str]:
        """Put the writer's work back. Returns what had to be put back."""
        put_back: list[str] = []
        if self._restore_refs():
            put_back.append("(Git refs, including HEAD)")
        if self._restore_head():
            put_back.append("(HEAD: the command committed or switched branch)")
        if self._restore_index():
            put_back.append("(git's staging area)")
        if _restore_metadata_file(
            self.exclude_root, self.exclude_rel, self.exclude_copy, self.exclude_existed,
        ):
            put_back.append("(.git/info/exclude)")
        if _restore_metadata_file(
            self.stash_log_root, self.stash_log_rel,
            self.stash_log_copy, self.stash_log_existed,
        ):
            put_back.append("(stash reflog)")
        after = _dirty(str(self.root))
        for rel in sorted(set(self.before) | set(after)):
            path = self.root / rel
            if rel in self.before:
                was = self.before[rel]
                if _digest(path) == was:
                    continue
                saved = self.backup / rel
                if was is None:
                    _remove_tree_path(self.root, rel)
                elif saved.exists() or saved.is_symlink():
                    _restore_file(self.root, rel, saved)
                else:
                    continue
                put_back.append(rel)
                continue
            parents = Path(rel).parents
            if any(
                (self.root / parent).is_symlink()
                or ((self.root / parent).exists() and not (self.root / parent).is_dir())
                for parent in parents if str(parent) != "."
            ):
                continue
            # Clean before the check: a tracked file goes back to what git
            # has; a new file the command made is removed, unless it's a
            # test cache.
            track_result = _git(str(self.root), "ls-files", "--error-unmatch", "--", rel)
            if track_result.returncode not in (0, 1):
                raise CheckError(track_result.stderr.decode(errors="replace").strip()
                                 or "git ls-files failed")
            tracked = track_result.returncode == 0
            if not tracked and _is_cache(rel):
                continue
            if tracked:
                parent_fd = _open_parent(self.root, rel, create=True)
                if parent_fd is None:
                    raise CheckError(f"couldn't create parent for {rel}")
                os.close(parent_fd)
                _remove_tree_path(self.root, rel)
                _git_checked(str(self.root), "checkout", "--", rel)
            else:
                _remove_tree_path(self.root, rel)
                _prune_empty(path.parent, self.root)
            put_back.append(rel)
        return put_back

    def close(self) -> None:
        shutil.rmtree(self.backup, ignore_errors=True)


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
    cancel_signal: threading.Event | None = None,
) -> dict[str, Any]:
    """Run command in working_dir and put back any change it makes to work
    git doesn't ignore. See the module docstring."""
    if cancel_signal is not None and cancel_signal.is_set():
        return {"error": "Command cancelled"}
    repo_lock = _repo_lock(working_dir)
    tree_lock = _tree_lock(working_dir)
    repo_lock.acquire_write()
    try:
        tree_lock.acquire()
    except BaseException:
        repo_lock.release_write()
        raise
    try:
        return _run_guarded(command, working_dir, timeout=timeout, max_output=max_output,
                            env=env, writer_busy=writer_busy, cancel_signal=cancel_signal)
    finally:
        tree_lock.release()
        repo_lock.release_write()


def _run_guarded(
    command: str, working_dir: str, *, timeout: int, max_output: int | None,
    env: dict[str, str] | None, writer_busy: Callable[[], bool],
    cancel_signal: threading.Event | None,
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
                              max_output=max_output, env=env, kill_leftovers=True,
                              cancel_signal=cancel_signal)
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
    cancel_signal_provider: Callable[[], threading.Event] | None = None,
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
        cancel_signal = cancel_signal_provider() if cancel_signal_provider else None
        result = run_guarded(command, working_dir, timeout=timeout,
                             writer_busy=writer_busy, cancel_signal=cancel_signal)
        if note:
            result["note"] = note
        return cap_streams(result, rs.tool_output_chars, session_id)

    return run_check
