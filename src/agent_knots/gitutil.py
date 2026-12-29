"""Git helpers shared by the review/filesystem-browse routers and the
session manager's per-session branch handling.

Lives at the package root rather than under cockpit/web/ because
session/manager.py needs it too, and importing from the web layer into
the session layer would invert the dependency direction.
"""

import asyncio
import hashlib
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

# Branch operations (checkout in particular) can take appreciably longer
# than the read-only queries _run_git's default covers — a checkout that
# rewrites a large working tree blows straight through 10s.
_BRANCH_TIMEOUT = 30


def _run_git(repo: Path, args: list[str], timeout: int = 10) -> subprocess.CompletedProcess:
    """Run a git command scoped to a workspace repo the user configured
    themselves (Project.repository) — never an arbitrary path, never
    shell=True (no injection risk from list-form subprocess args).

    Deliberately no check=True: callers inspect returncode/stderr and
    decide for themselves, since most git "failures" here (not a repo,
    branch already exists) are expected conditions rather than errors.
    """
    return subprocess.run(
        ["git", *args], cwd=str(repo), capture_output=True, text=True, timeout=timeout,
    )


def _parse_numstat(stdout: str) -> list[dict]:
    items = []
    for line in stdout.splitlines():
        parts = line.split("\t")
        if len(parts) == 3:
            added, deleted, path = parts
            items.append({
                "path": path,
                "added": int(added) if added.isdigit() else 0,
                "deleted": int(deleted) if deleted.isdigit() else 0,
            })
    return items


def _git_untracked(repo: Path) -> list[str]:
    """Untracked, non-ignored files — exactly the set `git add -A` would
    pick up beyond tracked modifications."""
    result = _run_git(repo, ["ls-files", "--others", "--exclude-standard"])
    if result.returncode != 0:
        return []
    return [p for p in result.stdout.splitlines() if p.strip()]


def _git_diff_stat(repo: Path) -> list[dict]:
    """Per-file added/deleted line counts for uncommitted changes.

    Covers tracked modifications AND untracked (non-ignored) files.
    The untracked half matters more than it sounds: `git diff` ignores
    them entirely, but Review's approve runs `git add -A`, so leaving
    them out meant the most common thing an agent does — creating a new
    file — was invisible in review while still being committed by it.
    Reviewers could approve a change they were never shown. Filtering
    with --exclude-standard keeps this set exactly aligned with what
    `git add -A` would actually stage.
    """
    items = _parse_numstat(_run_git(repo, ["diff", "--numstat"]).stdout)
    for path in _git_untracked(repo):
        # --no-index against /dev/null gives the added-line count, and
        # reports "-" for binary the same way a tracked diff would.
        # It exits 1 whenever there *is* a difference, so returncode
        # can't be used as a failure signal here.
        stat = _parse_numstat(
            _run_git(repo, ["diff", "--no-index", "--numstat", "--", "/dev/null", path]).stdout,
        )
        items.append({
            "path": path,
            "added": stat[0]["added"] if stat else 0,
            "deleted": 0,
        })
    return items


def _git_diff_for_file(repo: Path, path: str, *, context_lines: int | None = None) -> str:
    """Unified diff for one uncommitted file.

    Falls back to a --no-index diff against /dev/null for untracked
    files, which plain `git diff` renders as empty — the reviewer needs
    to see the contents of a file approve is about to commit.
    """
    ctx = [f"-U{context_lines}"] if context_lines is not None else []
    diff = _run_git(repo, ["diff", *ctx, "--", path]).stdout
    if diff.strip():
        return diff
    if path in _git_untracked(repo):
        return _run_git(repo, ["diff", "--no-index", *ctx, "--", "/dev/null", path]).stdout
    return diff


def review_base(repo: Path, base: str) -> str | None:
    """The commit a task branch's work is measured from: the merge-base
    of `base` and what's checked out in `repo`. None when there is no
    such base (the base branch doesn't exist here, e.g. a repo whose
    trunk is called something else), in which case review falls back to
    uncommitted changes alone, as it always did."""
    if not base:
        return None
    result = _run_git(repo, ["merge-base", base, "HEAD"])
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def _git_review_stat(repo: Path, base_commit: str | None) -> list[dict]:
    """Every file a task branch changed: what it committed since
    `base_commit` plus anything still uncommitted (untracked files
    included), each with added/deleted line counts and `committed`: True
    when the file has no uncommitted changes left, i.e. it is already
    on the branch and approving it commits nothing.

    Without a base this is exactly _git_diff_stat, all uncommitted.
    Reviewing only uncommitted changes hid an agent's work whenever it
    committed as it went, which left Review empty with nothing to read.
    """
    pending = _git_diff_stat(repo)
    uncommitted = {f["path"] for f in pending}
    if not base_commit:
        return [{**f, "committed": False} for f in pending]
    # Working tree against the base: committed and uncommitted tracked
    # changes in one diff, so a file edited in both counts once.
    items = _parse_numstat(_run_git(repo, ["diff", "--numstat", base_commit]).stdout)
    seen = {f["path"] for f in items}
    items += [f for f in pending if f["path"] not in seen]  # untracked files
    return [{**f, "committed": f["path"] not in uncommitted} for f in items]


def _git_review_diff_for_file(
    repo: Path, base_commit: str | None, path: str, *, context_lines: int | None = None,
) -> str:
    """One file's diff for review: everything the branch changed in it
    since `base_commit`, uncommitted edits included. Falls back to the
    uncommitted-only diff without a base, and for untracked files.
    Pass a large `context_lines` (e.g. 999999) to return the full file
    with diff annotations so the UI can expand unchanged context."""
    ctx = [f"-U{context_lines}"] if context_lines is not None else []
    if base_commit:
        diff = _run_git(repo, ["diff", *ctx, base_commit, "--", path]).stdout
        if diff.strip():
            return diff
    return _git_diff_for_file(repo, path, context_lines=context_lines)


def _github_url_from_remote(remote_url: str) -> str | None:
    """Best-effort parse of a git remote URL into a browsable
    https://github.com/owner/repo link, covering the SSH, ssh://, and
    HTTPS forms `git remote get-url origin` can return."""
    url = remote_url.strip()
    if url.endswith(".git"):
        url = url[:-4]
    for pattern in (r"^git@github\.com:(.+)$", r"^ssh://git@github\.com/(.+)$", r"^https?://github\.com/(.+)$"):
        m = re.match(pattern, url)
        if m:
            return f"https://github.com/{m.group(1)}"
    return None


# ── managed workspace clones ─────────────────────────────────────────────────

# A clone pulls a whole history over the network; _BRANCH_TIMEOUT is
# nowhere near enough. A push is network-bound too, but bounded by the
# size of one branch rather than the entire repo.
_CLONE_TIMEOUT = 600
_PUSH_TIMEOUT = 120
# A read-only `gh pr view` should answer in seconds; on a stalled
# network, give up well before a push would.
_PR_STATE_TIMEOUT = 20

_REMOTE_URL_PREFIXES = ("https://", "http://", "ssh://", "git://", "git@")


def is_remote_url(source: str) -> bool:
    """True if `source` looks like something to clone over the network
    rather than a path on disk."""
    return source.strip().startswith(_REMOTE_URL_PREFIXES)


def repo_name_from_source(source: str, fallback: str) -> str:
    """Derive a directory name from a clone source.

    Both URL and local-path forms reduce to their last segment with any
    .git suffix removed: ".../owner/repo.git" and "/home/me/repo" both
    give "repo". Anything that doesn't reduce to a usable directory name
    (empty source, "/", a bare host) gives `fallback` — the caller
    passes the workspace slug, which is already unique.
    """
    text = source.strip().rstrip("/")
    if not text:
        return fallback
    # Works for both separators: an scp-style "git@host:owner/repo" ends
    # in a /-segment too, and a Windows-ish path can't reach here.
    segment = text.rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    if segment.endswith(".git"):
        segment = segment[:-4]
    segment = re.sub(r"[^A-Za-z0-9._-]+", "-", segment).strip("-.")
    return segment or fallback


def unique_clone_dir(root: Path, repo_name: str) -> Path:
    """Pick a not-yet-taken directory under `root` for a managed clone.

    Same -2/-3 suffix loop as the workspace-id slugifier, but deduping
    against directories on disk rather than project ids: the folder is
    named after the *repo*, and two different workspaces can
    legitimately want the same repo name (two forks, or the same repo
    attached twice).

    Lives here rather than in the web routes so the CLI can create a
    managed workspace too, without importing from the web layer.
    """
    candidate = root / repo_name
    n = 2
    while candidate.exists():
        candidate = root / f"{repo_name}-{n}"
        n += 1
    return candidate


def remote_url(repo: Path, name: str = "origin") -> str | None:
    """URL of a named remote, or None if it isn't configured."""
    result = _run_git(repo, ["remote", "get-url", name])
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


@dataclass
class CloneResult:
    path: str = ""
    failed_reason: str = ""

    @property
    def ok(self) -> bool:
        return not self.failed_reason


def clone_into(source: str, dest: Path) -> CloneResult:
    """Clone `source` into `dest`, which must not already exist.

    Never raises — every failure returns a CloneResult carrying
    failed_reason, so the caller can surface git's own words rather than
    a stack trace.

    Cloning from a local path is the fast, offline case, but it leaves
    `origin` pointing at that local checkout, so a later push would push
    back into the user's own repo instead of upstream. When the source
    has an origin of its own we adopt it and demote the local path to a
    `local` remote; when it has none (a repo that only ever existed on
    this machine) origin stays pointing at the source, which is then the
    only correct answer.
    """
    try:
        if dest.exists() and any(dest.iterdir()):
            return CloneResult(failed_reason=f"{dest} already exists and is not empty")

        dest.parent.mkdir(parents=True, exist_ok=True)
        local_source = None if is_remote_url(source) else Path(source).expanduser()
        if local_source is not None:
            if not local_source.exists():
                return CloneResult(failed_reason=f"{local_source} does not exist")
            if not is_repo(local_source):
                return CloneResult(failed_reason=f"{local_source} is not a git repository")
            source = str(local_source)

        result = subprocess.run(
            ["git", "clone", source, str(dest)],
            capture_output=True, text=True, timeout=_CLONE_TIMEOUT,
        )
        if result.returncode != 0:
            return CloneResult(failed_reason=result.stderr.strip() or "git clone failed")

        if local_source is not None:
            upstream = remote_url(local_source)
            if upstream:
                _run_git(dest, ["remote", "set-url", "origin", upstream])
                _run_git(dest, ["remote", "add", "local", str(local_source)])

        return CloneResult(path=str(dest))
    except subprocess.TimeoutExpired:
        return CloneResult(failed_reason=f"git clone timed out after {_CLONE_TIMEOUT}s")
    except (OSError, subprocess.SubprocessError) as e:
        return CloneResult(failed_reason=f"git unavailable: {e}")


async def clone_into_async(source: str, dest: Path) -> CloneResult:
    """clone_into off the event loop — see ensure_session_branch_async."""
    return await asyncio.to_thread(clone_into, source, dest)


def init_repo(path: Path) -> bool:
    """`git init` an existing directory. True on success.

    Only used for a managed workspace created empty, where git is
    optional — Review and the task workflow both work without it.
    """
    try:
        return _run_git(path, ["init"]).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@dataclass
class PushResult:
    branch: str = ""
    remote: str = ""
    failed_reason: str = ""

    @property
    def ok(self) -> bool:
        return not self.failed_reason


def push_branch(repo: Path, name: str, remote: str = "origin") -> PushResult:
    """Push `name` to `remote`, setting upstream. Never raises."""
    try:
        if not is_repo(repo):
            return PushResult(failed_reason="not a git repository")
        if not branch_exists(repo, name):
            return PushResult(failed_reason=f"branch {name!r} does not exist")
        if remote_url(repo, remote) is None:
            return PushResult(failed_reason=f"no {remote!r} remote configured")

        result = _run_git(
            repo, ["push", "--set-upstream", remote, name], timeout=_PUSH_TIMEOUT,
        )
        if result.returncode != 0:
            return PushResult(failed_reason=result.stderr.strip() or "git push failed")
        return PushResult(branch=name, remote=remote)
    except subprocess.TimeoutExpired:
        return PushResult(failed_reason=f"git push timed out after {_PUSH_TIMEOUT}s")
    except (OSError, subprocess.SubprocessError) as e:
        return PushResult(failed_reason=f"git unavailable: {e}")


async def push_branch_async(repo: Path, name: str, remote: str = "origin") -> PushResult:
    """push_branch off the event loop."""
    return await asyncio.to_thread(push_branch, repo, name, remote)


@dataclass
class MergeResult:
    branch: str = ""
    into: str = ""
    commits: int = 0
    conflicts: list[str] = field(default_factory=list)
    failed_reason: str = ""

    @property
    def ok(self) -> bool:
        return not self.failed_reason


def _conflicted_files(repo: Path) -> list[str]:
    result = _run_git(repo, ["diff", "--name-only", "--diff-filter=U"])
    return [p for p in result.stdout.splitlines() if p.strip()]


def merge_branch(repo: Path, branch: str, into: str) -> MergeResult:
    """Merge `branch` into `into`, leaving HEAD on `into`. Never raises.

    Every refusal happens *before* anything is modified, and the one
    that can't — a conflict, which git only discovers mid-merge — is
    unwound with `merge --abort`. A half-merged working tree is far
    worse than a failed action: it strands the repo in a state the user
    didn't ask for and has to resolve by hand, possibly while an agent
    is about to wake up in it.

    Note this moves HEAD, so callers must ensure no live session owns
    the working directory (SessionManager._repo_writers). That check
    can't live here — gitutil is deliberately below the session layer.
    """
    try:
        if not is_repo(repo):
            return MergeResult(failed_reason="not a git repository")
        if not branch_exists(repo, branch):
            return MergeResult(failed_reason=f"branch {branch!r} does not exist")
        if not branch_exists(repo, into):
            return MergeResult(failed_reason=f"branch {into!r} does not exist")
        if branch == into:
            return MergeResult(failed_reason="cannot merge a branch into itself")

        # Uncommitted work would be carried onto `into` by the checkout
        # below and swept into someone else's history.
        if is_dirty(repo):
            return MergeResult(
                failed_reason="working tree has uncommitted changes — commit or discard them first",
            )

        ahead = commits_ahead(repo, branch, into)
        if ahead == 0:
            return MergeResult(
                branch=branch, into=into,
                failed_reason=f"{branch!r} has nothing that {into!r} doesn't already have",
            )
        if ahead < 0:
            return MergeResult(failed_reason="could not compare the branches")

        original = current_branch(repo)
        if _run_git(repo, ["checkout", into], timeout=_BRANCH_TIMEOUT).returncode != 0:
            return MergeResult(failed_reason=f"could not check out {into!r}")

        result = _run_git(
            repo,
            ["merge", "--no-ff", "-m", f"Merge {branch} into {into}", branch],
            timeout=_BRANCH_TIMEOUT,
        )
        if result.returncode != 0:
            conflicts = _conflicted_files(repo)
            _run_git(repo, ["merge", "--abort"], timeout=_BRANCH_TIMEOUT)
            # Put HEAD back where it was, so a refused merge leaves the
            # repo exactly as it found it.
            if original and original != into:
                _run_git(repo, ["checkout", original], timeout=_BRANCH_TIMEOUT)
            reason = (
                f"merge conflicts in: {', '.join(conflicts)}" if conflicts
                else (result.stderr.strip() or "git merge failed")
            )
            return MergeResult(branch=branch, into=into, conflicts=conflicts, failed_reason=reason)

        return MergeResult(branch=branch, into=into, commits=ahead)
    except subprocess.TimeoutExpired:
        return MergeResult(failed_reason=f"git merge timed out after {_BRANCH_TIMEOUT}s")
    except (OSError, subprocess.SubprocessError) as e:
        return MergeResult(failed_reason=f"git unavailable: {e}")


async def merge_branch_async(repo: Path, branch: str, into: str) -> MergeResult:
    """merge_branch off the event loop."""
    return await asyncio.to_thread(merge_branch, repo, branch, into)


def gh_available() -> bool:
    """Whether the GitHub CLI is installed and authenticated.

    Surfaced to the UI so the pull-request option can be disabled rather
    than offered and then failing at the one moment a user expects work
    to be published. `gh auth status` exits non-zero when unauthenticated,
    which is the distinction that matters — installed-but-logged-out is
    just as unusable as absent.
    """
    try:
        return subprocess.run(
            ["gh", "auth", "status"], capture_output=True, text=True, timeout=10,
        ).returncode == 0
    except (FileNotFoundError, OSError, subprocess.SubprocessError):
        return False


@dataclass
class PullRequestResult:
    url: str = ""
    failed_reason: str = ""

    @property
    def ok(self) -> bool:
        return not self.failed_reason


def open_pull_request(
    repo: Path, branch: str, base: str, title: str, body: str = "",
) -> PullRequestResult:
    """Open a PR for `branch` against `base` using the `gh` CLI.

    Shelling out rather than calling the GitHub API keeps agent-knots
    free of token storage, OAuth and outbound HTTP of its own, and
    inherits enterprise GitHub, SSO and token refresh from a tool that
    already solves them. Same call shape as _run_git: list-form args, no
    shell=True, returncode inspected rather than trusted.

    A missing or unauthenticated `gh` is reported as such — the one
    failure a user can actually act on, and one that a bare non-zero
    exit would bury.
    """
    try:
        result = subprocess.run(
            [
                "gh", "pr", "create",
                "--head", branch, "--base", base,
                "--title", title or branch,
                "--body", body or "",
            ],
            cwd=str(repo), capture_output=True, text=True, timeout=_PUSH_TIMEOUT,
        )
    except FileNotFoundError:
        return PullRequestResult(
            failed_reason="the GitHub CLI (`gh`) isn't installed — install it, or "
                          "set this workspace to merge locally instead",
        )
    except subprocess.TimeoutExpired:
        return PullRequestResult(failed_reason=f"gh pr create timed out after {_PUSH_TIMEOUT}s")
    except OSError as e:
        return PullRequestResult(failed_reason=f"gh unavailable: {e}")

    if result.returncode != 0:
        stderr = result.stderr.strip()
        if "auth login" in stderr or "not logged" in stderr.lower():
            return PullRequestResult(
                failed_reason="the GitHub CLI isn't authenticated — run `gh auth login`",
            )
        return PullRequestResult(failed_reason=stderr or "gh pr create failed")

    # gh prints the PR URL on stdout; take the last URL-looking line so a
    # leading notice doesn't get mistaken for it.
    lines = [ln.strip() for ln in reversed(result.stdout.splitlines())]
    url = next((ln for ln in lines if ln.startswith("http")), "")
    return PullRequestResult(url=url)


async def open_pull_request_async(
    repo: Path, branch: str, base: str, title: str, body: str = "",
) -> PullRequestResult:
    """open_pull_request off the event loop."""
    return await asyncio.to_thread(open_pull_request, repo, branch, base, title, body)


def ahead_of_remote(repo: Path, branch: str, remote: str = "origin") -> int:
    """How many commits `branch` has that `remote/branch` doesn't.

    A local merge leaves the base branch ahead only locally — nothing
    pushes it. Surfacing that is what stops "merged" being mistaken for
    "in the remote mainline". -1 when there's no remote-tracking ref to
    compare against, which is the normal case for a repo with no remote
    and is not an error.
    """
    if remote_url(repo, remote) is None:
        return -1
    ref = f"{remote}/{branch}"
    if _run_git(repo, ["rev-parse", "--verify", "--quiet", ref]).returncode != 0:
        return -1
    return commits_ahead(repo, branch, ref)


# ── per-session branches ─────────────────────────────────────────────────────


def is_repo(repo: Path) -> bool:
    """True if repo is inside a git working tree."""
    try:
        return _run_git(repo, ["rev-parse", "--git-dir"]).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def current_branch(repo: Path) -> str | None:
    """Name of the checked-out branch, or None if detached/unavailable.

    Detached HEAD reports the literal string "HEAD", which is not a
    branch name — callers need to tell those apart, hence None.
    """
    result = _run_git(repo, ["rev-parse", "--abbrev-ref", "HEAD"])
    if result.returncode != 0:
        return None
    name = result.stdout.strip()
    return None if name in ("", "HEAD") else name


def is_dirty(repo: Path) -> bool:
    """True if the working tree has uncommitted changes."""
    result = _run_git(repo, ["status", "--porcelain"])
    return result.returncode == 0 and bool(result.stdout.strip())


def branch_exists(repo: Path, name: str) -> bool:
    return _run_git(repo, ["show-ref", "--verify", "--quiet", f"refs/heads/{name}"]).returncode == 0


def commits_ahead(repo: Path, name: str, base: str) -> int:
    """How many commits `name` has that `base` does not. -1 if unknown.

    -1 rather than 0 on failure matters: callers use "is this zero?" to
    decide a branch is safe to delete, and an unanswerable question must
    never read as "yes, safe".
    """
    result = _run_git(repo, ["rev-list", "--count", f"{base}..{name}"])
    if result.returncode != 0:
        return -1
    try:
        return int(result.stdout.strip())
    except ValueError:
        return -1


def _slugify(text: str, max_len: int = 40) -> str:
    """Lowercase, punctuation-free, hyphen-separated. Falls back to
    'task' for a blank/symbols-only title rather than an empty slug."""
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:max_len].rstrip("-") or "task"


def _slug_words(text: str, max_len: int) -> str:
    """Like _slugify, but cuts at a word boundary and returns "" for
    blank input. Used for the readable branch names; _slugify stays as is
    because legacy branch names must keep resolving exactly."""
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    if len(s) <= max_len:
        return s
    cut = s[:max_len]
    if s[max_len] != "-" and "-" in cut:
        cut = cut[: cut.rindex("-")]
    return cut.rstrip("-")


def session_branch_name(task_id: str | None, task_title: str, session_id: str) -> str:
    """Branch name for a session — task-scoped, not session-scoped.

    Deliberately keyed on the *task*, not the session: sessions aren't
    persisted anywhere, so resuming a task later means starting a brand
    new session, and it must land back on the same branch (same
    uncommitted changes, same history) rather than a fresh one off base
    that orphans whatever the previous session left behind.

    Derived from the task's title (readable — "knots/fix-login-bug-a1b2c3"
    beats an opaque id) plus a short hash of the task id for uniqueness,
    since titles aren't unique (two tasks can share one, or both be
    blank) but ids always are.
    """
    if not task_id:
        return f"knots/session-{session_id}"
    short_id = hashlib.sha1(task_id.encode()).hexdigest()[:6]
    return f"knots/{_slugify(task_title)}-{short_id}"


@dataclass
class BranchResult:
    """Outcome of ensure_session_branch / ensure_worktree.
    skipped_reason set = no branch.

    worktree is set when the branch lives in its own git worktree (the
    session's working directory), so the user's own checkout is never
    moved. worktree_created says whether this call made it, which is what
    teardown keys off: only remove worktrees we created.
    """
    name: str | None = None
    created: bool = False
    base: str = ""
    skipped_reason: str | None = None
    worktree: str | None = None
    worktree_created: bool = False


# ── branch names ─────────────────────────────────────────────────────────

BRANCH_PREFIX = "knots/"


def task_branch_name(task_title: str) -> str:
    """Readable branch for a task: knots/<title-slug>, e.g.
    "knots/persist-transcripts-as-they-stream". The chosen name is stored
    on the task (Task.branch), so it doesn't need a hash to be found
    again; unique_branch_name() adds -2, -3... on a clash."""
    return BRANCH_PREFIX + (_slug_words(task_title, 50) or "task")


def adhoc_branch_name(session_name: str, prompt: str) -> str:
    """Branch for a session with no task: the agent's name plus what it
    was asked to do, e.g. "knots/witty-sparrow-write-a-proof-file"."""
    name = _slug_words(session_name, 30) or "session"
    what = _slug_words(prompt, 32)
    return BRANCH_PREFIX + (f"{name}-{what}" if what else name)


def task_branch(task) -> str:
    """The branch a task's work is on: the one recorded on the task, or
    the legacy hash-suffixed name for tasks that predate Task.branch."""
    return getattr(task, "branch", "") or session_branch_name(task.id, task.title, "")


def unique_branch_name(repo: Path, desired: str) -> str:
    """desired, or desired-2, desired-3... whichever doesn't exist yet."""
    if not branch_exists(repo, desired):
        return desired
    n = 2
    while branch_exists(repo, f"{desired}-{n}"):
        n += 1
    return f"{desired}-{n}"


# ── worktrees ────────────────────────────────────────────────────────────


def list_worktrees(repo: Path) -> list[tuple[Path, str | None]]:
    """(path, branch) for every worktree of repo, the main one first.
    branch is None for a detached HEAD."""
    try:
        result = _run_git(repo, ["worktree", "list", "--porcelain"])
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []
    out: list[tuple[Path, str | None]] = []
    path: Path | None = None
    branch: str | None = None
    for line in result.stdout.splitlines() + [""]:
        if line.startswith("worktree "):
            path, branch = Path(line[len("worktree "):]), None
        elif line.startswith("branch "):
            ref = line[len("branch "):]
            branch = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref
        elif not line.strip() and path is not None:
            out.append((path, branch))
            path, branch = None, None
    return out


def worktree_for_branch(repo: Path, branch: str) -> Path | None:
    """Where `branch` is checked out (a linked worktree, or the main
    checkout itself), or None if it isn't checked out anywhere."""
    for path, b in list_worktrees(repo):
        if b == branch:
            return path
    return None


def main_repo_of(path: Path) -> Path | None:
    """The main checkout a (possibly linked) worktree belongs to."""
    try:
        result = _run_git(
            path, ["rev-parse", "--path-format=absolute", "--git-common-dir"],
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0 or not result.stdout.strip():
        return None
    return Path(result.stdout.strip()).parent


def is_linked_worktree(path: Path) -> bool:
    """True for a `git worktree add` checkout, False for a main checkout."""
    main = main_repo_of(path)
    try:
        return main is not None and main.resolve() != Path(path).resolve()
    except OSError:
        return False


def worktree_path(root: Path, repo: Path, branch: str) -> Path:
    """Where agent-knots puts a branch's worktree:
    <root>/<repo-name>-<hash>/<branch-without-prefix>."""
    repo = Path(repo).resolve()
    key = hashlib.sha1(str(repo).encode()).hexdigest()[:6]
    leaf = branch[len(BRANCH_PREFIX):] if branch.startswith(BRANCH_PREFIX) else branch
    return Path(root) / f"{_slug_words(repo.name, 40) or 'repo'}-{key}" / leaf.replace("/", "-")


def ensure_worktree(repo: Path, name: str, base: str, dest: Path) -> BranchResult:
    """Give `name` its own worktree at dest, creating the branch from
    `base` if needed. Never raises; never touches the main checkout.

    If the branch is already checked out somewhere (an earlier session's
    worktree, or the main checkout from before worktrees existed), that
    location is reused: git won't check one branch out twice.
    """
    try:
        if not is_repo(repo):
            return BranchResult(skipped_reason="not a git repository")
        # Forget worktrees whose folders were deleted by hand: git keeps
        # listing them (as "prunable"), and reusing one would start the
        # agent in a directory that doesn't exist.
        _run_git(repo, ["worktree", "prune"], timeout=_BRANCH_TIMEOUT)
        existing = worktree_for_branch(repo, name)
        if existing is not None and existing.is_dir():
            return BranchResult(name=name, created=False, base=base, worktree=str(existing))

        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        created = not branch_exists(repo, name)
        args = ["worktree", "add", str(dest)]
        args += ["-b", name, base] if created else [name]
        result = _run_git(repo, args, timeout=_BRANCH_TIMEOUT)
        if result.returncode != 0:
            return BranchResult(skipped_reason=f"worktree add failed: {result.stderr.strip()}")
        return BranchResult(
            name=name, created=created, base=base, worktree=str(dest), worktree_created=True,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return BranchResult(skipped_reason=f"git unavailable: {e}")


async def ensure_worktree_async(repo: Path, name: str, base: str, dest: Path) -> BranchResult:
    return await asyncio.to_thread(ensure_worktree, repo, name, base, dest)


def remove_worktree_if_empty(
    worktree: Path, name: str, base: str, *, delete_branch: bool,
) -> bool:
    """Remove a session's worktree if it holds no work: no commits beyond
    base and nothing uncommitted. Optionally delete the branch too.
    True if removed. Never raises; never touches the main checkout's HEAD.
    """
    try:
        main = main_repo_of(worktree)
        if main is None or not is_linked_worktree(worktree):
            return False
        if commits_ahead(main, name, base) != 0 or is_dirty(worktree):
            return False
        removed = _run_git(main, ["worktree", "remove", str(worktree)], timeout=_BRANCH_TIMEOUT)
        if removed.returncode != 0:
            return False
        if delete_branch:
            _run_git(main, ["branch", "-d", name], timeout=_BRANCH_TIMEOUT)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


async def remove_worktree_if_empty_async(
    worktree: Path, name: str, base: str, *, delete_branch: bool,
) -> bool:
    return await asyncio.to_thread(
        remove_worktree_if_empty, worktree, name, base, delete_branch=delete_branch,
    )


def remove_worktree_force(worktree: Path, name: str | None) -> bool:
    """Remove a worktree and (if given) its branch, discarding any work.
    The explicit "really get rid of it" action (wastebin delete). Never
    raises."""
    try:
        main = main_repo_of(worktree)
        if main is None or not is_linked_worktree(worktree):
            return False
        ok = _run_git(
            main, ["worktree", "remove", "--force", str(worktree)], timeout=_BRANCH_TIMEOUT,
        ).returncode == 0
        if name:
            _run_git(main, ["branch", "-D", name], timeout=_BRANCH_TIMEOUT)
        return ok
    except (OSError, subprocess.SubprocessError):
        return False


def ensure_session_branch(repo: Path, name: str, base: str) -> BranchResult:
    """Check out `name`, creating it from `base` if it doesn't exist.

    Never raises — every failure path returns a BranchResult carrying a
    skipped_reason instead, because a git problem must not stop an agent
    session from starting.

    A dirty working tree is deliberately NOT a skip condition: `git
    checkout -b` carries uncommitted changes onto the new branch, which
    is git's own behaviour and loses nothing. Only if git itself refuses
    (the checkout would clobber something) do we skip.
    """
    try:
        if not is_repo(repo):
            return BranchResult(skipped_reason="not a git repository")

        if branch_exists(repo, name):
            result = _run_git(repo, ["checkout", name], timeout=_BRANCH_TIMEOUT)
            if result.returncode != 0:
                return BranchResult(skipped_reason=f"checkout failed: {result.stderr.strip()}")
            return BranchResult(name=name, created=False, base=base)

        result = _run_git(repo, ["checkout", "-b", name, base], timeout=_BRANCH_TIMEOUT)
        if result.returncode != 0:
            return BranchResult(skipped_reason=f"branch create failed: {result.stderr.strip()}")
        return BranchResult(name=name, created=True, base=base)
    except (OSError, subprocess.SubprocessError) as e:
        return BranchResult(skipped_reason=f"git unavailable: {e}")


async def ensure_session_branch_async(repo: Path, name: str, base: str) -> BranchResult:
    """ensure_session_branch off the event loop.

    _run_git is synchronous, so calling it directly from async session
    startup would stall every other request for the full timeout.
    """
    return await asyncio.to_thread(ensure_session_branch, repo, name, base)


def delete_branch_if_empty(repo: Path, name: str, base: str) -> bool:
    """Delete `name` if it has no commits beyond `base` AND a clean
    working tree. True if deleted.

    The dirty-tree check matters: commits currently only happen via the
    Review screen's Approve action, so a session that's done real,
    uncommitted work still has zero commits ahead of base. Without also
    checking is_dirty, this would call the branch "empty", delete it,
    and checkout base — which carries the uncommitted changes along
    with it (git's own checkout semantics), landing an unreviewed
    agent's work on base's working tree instead of keeping it isolated.

    Never raises. Uses `branch -d` (safe delete) rather than -D, and
    bails without deleting if the base can't be checked out first —
    leaving HEAD somewhere unexpected would be worse than an extra
    branch lying around.
    """
    try:
        if commits_ahead(repo, name, base) != 0:
            return False
        if is_dirty(repo):
            return False
        if _run_git(repo, ["checkout", base], timeout=_BRANCH_TIMEOUT).returncode != 0:
            return False
        return _run_git(repo, ["branch", "-d", name], timeout=_BRANCH_TIMEOUT).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


async def delete_branch_if_empty_async(repo: Path, name: str, base: str) -> bool:
    return await asyncio.to_thread(delete_branch_if_empty, repo, name, base)


def delete_branch_force(repo: Path, name: str, base: str) -> bool:
    """Delete `name` unconditionally — regardless of commits or a dirty
    tree. True if deleted.

    Unlike delete_branch_if_empty, this is an explicit "yes, really get
    rid of it" action (wastebin cleanup only) — never called
    automatically. Still never raises, and still checks out base first
    for the same reason: leaving HEAD somewhere unexpected is worse
    than a branch that didn't get deleted.
    """
    try:
        if _run_git(repo, ["checkout", base], timeout=_BRANCH_TIMEOUT).returncode != 0:
            return False
        return _run_git(repo, ["branch", "-D", name], timeout=_BRANCH_TIMEOUT).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


async def delete_branch_force_async(repo: Path, name: str, base: str) -> bool:
    return await asyncio.to_thread(delete_branch_force, repo, name, base)


def discard_branch(repo: Path, name: str) -> bool:
    """Throw away a task's branch and the worktree it's checked out in,
    with any uncommitted work. The "reject and delete branch" action in
    Review. Refuses (returns False) when the branch is the one checked
    out in the main checkout, because that's the user's own working
    copy. True when the branch is gone afterwards. Never raises."""
    try:
        main = main_repo_of(repo) or repo
        where = worktree_for_branch(main, name)
        if where is not None:
            if not is_linked_worktree(where):
                return False
            _run_git(main, ["worktree", "remove", "--force", str(where)], timeout=_BRANCH_TIMEOUT)
        if branch_exists(main, name):
            _run_git(main, ["branch", "-D", name], timeout=_BRANCH_TIMEOUT)
        return not branch_exists(main, name)
    except (OSError, subprocess.SubprocessError):
        return False


async def discard_branch_async(repo: Path, name: str) -> bool:
    return await asyncio.to_thread(discard_branch, repo, name)


# ── cleanup after merge ──────────────────────────────────────────────────────


@dataclass
class MergedCleanupResult:
    """What remove_merged_worktree did. `worktree` is the folder it
    removed ("" if none), `branch_deleted` whether the branch went too,
    and `skipped_reason` why it left something in place."""
    worktree: str = ""
    branch_deleted: bool = False
    skipped_reason: str = ""


def is_ancestor(repo: Path, commit: str, of: str) -> bool:
    """True when every commit on `commit` is already in `of`. False when
    either ref is missing or git can't say, never a guess of yes."""
    try:
        return _run_git(repo, ["merge-base", "--is-ancestor", commit, of]).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def remove_merged_worktree(
    repo: Path, branch: str, *, delete_branch: bool,
) -> MergedCleanupResult:
    """Tidy up after `branch` has been merged: remove the linked worktree
    it's checked out in and, if asked, the branch itself.

    Callers decide the branch is merged (a local merge, a merged pull
    request); this only refuses what would lose something or touch the
    user's own checkout:
      - the branch is checked out in the main checkout (that's theirs),
      - the worktree has uncommitted changes (they aren't in the merge).

    The branch is deleted with -D, because a squash- or rebase-merged
    pull request leaves commits git can't recognise as merged. Never
    raises.
    """
    try:
        main = main_repo_of(repo) or repo
        _run_git(main, ["worktree", "prune"], timeout=_BRANCH_TIMEOUT)
        out = MergedCleanupResult()
        where = worktree_for_branch(main, branch)
        if where is not None:
            if not is_linked_worktree(where):
                return MergedCleanupResult(
                    skipped_reason=f"{branch} is checked out in the main checkout",
                )
            if is_dirty(where):
                return MergedCleanupResult(
                    skipped_reason=f"{where} has uncommitted changes",
                )
            removed = _run_git(main, ["worktree", "remove", str(where)], timeout=_BRANCH_TIMEOUT)
            if removed.returncode != 0:
                return MergedCleanupResult(
                    skipped_reason=removed.stderr.strip() or "git worktree remove failed",
                )
            out.worktree = str(where)
        if delete_branch and branch_exists(main, branch):
            out.branch_deleted = _run_git(
                main, ["branch", "-D", branch], timeout=_BRANCH_TIMEOUT,
            ).returncode == 0
        return out
    except (OSError, subprocess.SubprocessError) as e:
        return MergedCleanupResult(skipped_reason=f"git unavailable: {e}")


def remove_worktree(repo: Path, path: Path) -> bool:
    """Remove a linked worktree of repo, uncommitted changes and all.
    The branch stays. Falls back to deleting the folder and pruning
    when git won't. Refuses symlinks, main checkouts, and worktrees
    belonging to a different repository. True if the folder is gone.
    Never raises."""
    try:
        target = Path(path)
        if target.is_symlink():
            return False
        target_main = main_repo_of(target)
        main = main_repo_of(repo) or repo
        resolved = target.resolve()
        if (
            target_main is None
            or target_main.resolve() != main.resolve()
            or resolved == target_main.resolve()
        ):
            return False
        _run_git(main, ["worktree", "remove", "--force", str(resolved)], timeout=_BRANCH_TIMEOUT)
        if resolved.exists():
            shutil.rmtree(resolved, ignore_errors=True)
            _run_git(main, ["worktree", "prune"], timeout=_BRANCH_TIMEOUT)
        return not resolved.exists()
    except (OSError, subprocess.SubprocessError):
        return False


async def remove_merged_worktree_async(
    repo: Path, branch: str, *, delete_branch: bool,
) -> MergedCleanupResult:
    return await asyncio.to_thread(
        remove_merged_worktree, repo, branch, delete_branch=delete_branch,
    )


def pull_request_state(repo: Path, url: str) -> str:
    """"MERGED", "OPEN" or "CLOSED" for a pull request, via the `gh`
    CLI. "" when gh is missing, logged out or can't say: the caller then
    leaves things as they are."""
    try:
        result = subprocess.run(
            ["gh", "pr", "view", url, "--json", "state", "--jq", ".state"],
            cwd=str(repo), capture_output=True, text=True, timeout=_PR_STATE_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if result.returncode != 0:
        return ""
    return result.stdout.strip().upper()
