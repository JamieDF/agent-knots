"""run_check: a reviewer runs tests in the writer's tree, and nothing it
changes there (outside ignored files) survives the call."""

import asyncio
import json
import subprocess
import threading
from pathlib import Path

import pytest

from agent_knots.review_checks import make_run_check_tool, run_guarded


def _git(wd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=wd, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    wd = tmp_path / "repo"
    wd.mkdir()
    _git(wd, "init", "-q", "-b", "main")
    _git(wd, "config", "user.email", "t@example.com")
    _git(wd, "config", "user.name", "t")
    (wd / ".gitignore").write_text(".cache/\n*.log\n")
    (wd / "app.py").write_text("x = 1\n")
    (wd / "clean.py").write_text("clean = True\n")
    (wd / "gone.py").write_text("bye\n")
    _git(wd, "add", ".")
    _git(wd, "commit", "-q", "-m", "init")
    # The writer's uncommitted work: an edit, a new file, a deletion.
    (wd / "app.py").write_text("x = 2  # writer's edit\n")
    (wd / "new_test.py").write_text("def test_it(): pass\n")
    (wd / "gone.py").unlink()
    return wd


def _invoke(tool, **kwargs):
    """Call a Strands tool the way an agent would (see strands gotchas)."""
    use = {"toolUseId": "t1", "name": tool.tool_name, "input": kwargs}

    async def run():
        last = None
        async for ev in tool.stream(use, {"agent": object()}):
            last = ev
        return last

    result = asyncio.run(run())["tool_result"]
    assert result["status"] == "success", result
    return json.loads(result["content"][0]["text"])


def test_runs_in_tree_and_reports_output(repo):
    r = run_guarded("cat app.py && ls", str(repo), timeout=20)
    assert r["exit_code"] == 0
    assert "writer's edit" in r["stdout"]
    assert "put_back" not in r


def test_puts_back_every_change_to_the_work(repo):
    cmd = ("echo hacked > app.py; echo hacked > clean.py; rm new_test.py; "
           "echo back > gone.py; mkdir -p pkg && echo junk > pkg/stray.py")
    r = run_guarded(cmd, str(repo), timeout=20)
    assert (repo / "app.py").read_text() == "x = 2  # writer's edit\n"
    assert (repo / "clean.py").read_text() == "clean = True\n"
    assert (repo / "new_test.py").read_text() == "def test_it(): pass\n"
    assert not (repo / "gone.py").exists()
    assert not (repo / "pkg").exists()
    assert "5 file(s)" in r["put_back"]


def test_leaves_ignored_files(repo):
    cmd = "mkdir -p .cache && echo c > .cache/x && echo l > run.log"
    r = run_guarded(cmd, str(repo), timeout=20)
    assert (repo / ".cache" / "x").exists()
    assert (repo / "run.log").exists()
    assert "put_back" not in r


def test_refuses_outside_git(tmp_path):
    r = run_guarded("echo hi", str(tmp_path), timeout=5)
    assert "git working tree" in r["error"]


def test_pre_cancelled_check_does_not_start(tmp_path):
    marker = tmp_path / "started"
    cancel_signal = threading.Event()
    cancel_signal.set()

    result = run_guarded(
        f"touch {marker}", str(tmp_path), timeout=5, cancel_signal=cancel_signal,
    )

    assert result["error"] == "Command cancelled"
    assert not marker.exists()


def test_tool_refuses_while_writer_busy(repo):
    tool = make_run_check_tool(str(repo), writer_busy=lambda: True)
    assert tool.tool_name == "run_check"
    out = _invoke(tool, command="echo hacked > app.py")
    assert "writer is working" in out["error"]
    assert (repo / "app.py").read_text() == "x = 2  # writer's edit\n"


def test_tool_schema_and_run(repo):
    tool = make_run_check_tool(str(repo))
    props = tool.tool_spec["inputSchema"]["json"]["properties"]
    assert set(props) == {"command", "timeout_seconds"}
    out = _invoke(tool, command="echo ok; echo hacked > app.py")
    assert out["stdout"].startswith("ok")
    assert "put_back" in out
    assert (repo / "app.py").read_text() == "x = 2  # writer's edit\n"


def _staged(repo: Path) -> str:
    return subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=repo,
                          capture_output=True, text=True).stdout


def test_command_that_stages_is_put_back(repo):
    """git checkout restores from the index: a command that runs git add
    (lint-staged does) must not get its own change "restored"."""
    cmd = "echo X >> clean.py && git add clean.py && echo Y >> app.py && git add app.py"
    r = run_guarded(cmd, str(repo), timeout=20)
    assert (repo / "clean.py").read_text() == "clean = True\n"
    assert (repo / "app.py").read_text() == "x = 2  # writer's edit\n"
    assert _staged(repo) == ""
    assert "put_back" in r


def test_writers_own_staged_work_survives(repo):
    _git(repo, "add", "app.py")
    run_guarded("git reset -q && echo hacked > app.py", str(repo), timeout=20)
    assert _staged(repo) == "app.py\n"
    assert (repo / "app.py").read_text() == "x = 2  # writer's edit\n"


def test_exec_bit_is_put_back(repo):
    r = run_guarded("chmod +x clean.py app.py", str(repo), timeout=20)
    assert not (repo / "clean.py").stat().st_mode & 0o111
    assert not (repo / "app.py").stat().st_mode & 0o111
    assert "2 file(s)" in r["put_back"]


def test_runs_from_a_subdirectory(repo):
    (repo / "sub").mkdir()
    (repo / "sub" / "t.py").write_text("t\n")
    run_guarded("echo hacked > ../clean.py && echo X > t.py && git add -A", str(repo / "sub"),
                timeout=20)
    assert (repo / "clean.py").read_text() == "clean = True\n"
    assert (repo / "sub" / "t.py").read_text() == "t\n"
    assert _staged(repo) == ""


def test_background_leftovers_are_stopped(repo):
    """Something the command leaves running mustn't write after the restore."""
    r = run_guarded("(sleep 1; echo late > clean.py) > /dev/null 2>&1 &", str(repo), timeout=20)
    import time
    time.sleep(1.5)
    assert (repo / "clean.py").read_text() == "clean = True\n"
    assert r["exit_code"] == 0


def test_writer_starting_mid_check_is_not_overwritten(repo):
    """If the writer starts a turn while the check runs, a restore could wipe
    its new edits: report instead of putting back."""
    busy = iter([False, True])
    tool = make_run_check_tool(str(repo), writer_busy=lambda: next(busy, True))
    out = _invoke(tool, command="echo writers-new-edit > clean.py")
    assert (repo / "clean.py").read_text() == "writers-new-edit\n"
    assert "nothing was put back" in out["warning"] and "clean.py" in out["warning"]
    assert "put_back" not in out


def test_two_checks_on_one_tree_take_turns(repo):
    """A second check mustn't back up the first one's half-done change as
    if it were the writer's work."""
    import threading

    cmds = ["echo one > clean.py; sleep 0.3", "sleep 0.5; echo two > clean.py"]
    threads = [threading.Thread(target=run_guarded, args=(c, str(repo)), kwargs={"timeout": 20})
               for c in cmds]
    threads[0].start()
    import time
    time.sleep(0.1)
    threads[1].start()
    for t in threads:
        t.join()
    assert (repo / "clean.py").read_text() == "clean = True\n"


def test_new_test_caches_are_left_quietly(repo):
    """A repo that doesn't ignore __pycache__ mustn't get "put back" noise."""
    r = run_guarded("mkdir -p __pycache__ && echo b > __pycache__/a.pyc && echo c > .coverage",
                    str(repo), timeout=20)
    assert (repo / "__pycache__" / "a.pyc").exists()
    assert "put_back" not in r


def _head(repo: Path) -> tuple[str, str]:
    def out(*a: str) -> str:
        return subprocess.run(["git", *a], cwd=repo, capture_output=True, text=True).stdout.strip()
    return out("symbolic-ref", "-q", "HEAD"), out("rev-parse", "HEAD")


def test_a_commit_by_the_command_is_put_back(repo):
    before = _head(repo)
    r = run_guarded("git add -A && git -c user.name=x -c user.email=x@x commit -qm sneaky",
                    str(repo), timeout=20)
    assert _head(repo) == before
    assert (repo / "app.py").read_text() == "x = 2  # writer's edit\n"
    assert (repo / "new_test.py").exists() and not (repo / "gone.py").exists()
    assert _staged(repo) == ""
    assert "HEAD" in r["put_back"]


def test_a_branch_switch_is_put_back(repo):
    _git(repo, "branch", "other")
    _git(repo, "stash", "-u")
    _git(repo, "checkout", "-q", "other")
    (repo / "only_other.py").write_text("o\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "other")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "stash", "pop")
    before = _head(repo)
    run_guarded("git stash -u -q && git checkout -q other", str(repo), timeout=20)
    assert _head(repo) == before
    assert (repo / "app.py").read_text() == "x = 2  # writer's edit\n"
    assert (repo / "new_test.py").exists()
    assert not (repo / "only_other.py").exists()


def test_detached_head_is_put_back(repo):
    _git(repo, "checkout", "-q", "--detach")
    before = _head(repo)
    run_guarded("git checkout -q main", str(repo), timeout=20)
    assert _head(repo) == before


def test_restores_file_replaced_by_directory(repo):
    run_guarded("rm app.py && mkdir app.py && echo junk > app.py/child.py",
                str(repo), timeout=20)
    assert (repo / "app.py").read_text() == "x = 2  # writer's edit\n"


def test_restore_does_not_follow_replaced_parent_symlink(repo, tmp_path):
    package = repo / "pkg"
    package.mkdir()
    tracked = package / "file.py"
    tracked.write_text("base\n")
    _git(repo, "add", "pkg/file.py")
    _git(repo, "commit", "-qm", "add package")
    tracked.write_text("writer edit\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "file.py"
    secret.write_text("must remain untouched\n")
    command = f"rm -rf pkg && ln -s {outside} pkg"

    run_guarded(command, str(repo), timeout=20)

    assert not (repo / "pkg").is_symlink()
    assert tracked.read_text() == "writer edit\n"
    assert secret.read_text() == "must remain untouched\n"


def test_restores_refs_stash_and_git_exclude(repo):
    exclude = Path(subprocess.run(
        ["git", "rev-parse", "--git-path", "info/exclude"], cwd=repo,
        check=True, capture_output=True, text=True,
    ).stdout.strip())
    if not exclude.is_absolute():
        exclude = repo / exclude
    before_exclude = exclude.read_bytes() if exclude.exists() else None
    before_refs = subprocess.run(
        ["git", "for-each-ref", "--format=%(refname) %(objectname)"], cwd=repo,
        check=True, capture_output=True, text=True,
    ).stdout
    command = (
        "git branch review-check-created && git tag review-check-tag && "
        "mkdir -p .git/info && echo '*.scratch' >> .git/info/exclude && "
        "git stash push -u -m review-check"
    )

    run_guarded(command, str(repo), timeout=20)

    after_refs = subprocess.run(
        ["git", "for-each-ref", "--format=%(refname) %(objectname)"], cwd=repo,
        check=True, capture_output=True, text=True,
    ).stdout
    assert after_refs == before_refs
    assert (exclude.read_bytes() if exclude.exists() else None) == before_exclude
    stash_list = subprocess.run(
        ["git", "stash", "list"], cwd=repo, check=True, capture_output=True, text=True,
    ).stdout
    assert stash_list == ""


def test_guard_keeps_index_copy_inside_private_backup(repo):
    from agent_knots.review_checks import _Guard

    guard = _Guard(str(repo))
    try:
        assert guard.index_copy.parent == guard.backup
        assert guard.backup.stat().st_mode & 0o777 == 0o700
    finally:
        guard.close()


def test_metadata_restore_does_not_follow_replaced_git_info_symlink(repo, tmp_path):
    info = repo / ".git" / "info"
    info.mkdir(exist_ok=True)
    exclude = info / "exclude"
    exclude.write_text("original exclude\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_exclude = outside / "exclude"
    outside_exclude.write_text("external data\n")
    command = f"rm -rf .git/info && ln -s {outside} .git/info"

    run_guarded(command, str(repo), timeout=20)

    assert not info.is_symlink()
    assert exclude.read_text() == "original exclude\n"
    assert outside_exclude.read_text() == "external data\n"


def test_restores_unborn_head(tmp_path):
    repo = tmp_path / "unborn"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "app.py").write_text("unborn work\n")
    head_before = subprocess.run(
        ["git", "symbolic-ref", "HEAD"], cwd=repo, check=True, capture_output=True, text=True,
    ).stdout.strip()

    run_guarded(
        "git add app.py && git -c user.name=x -c user.email=x@x commit -qm check",
        str(repo), timeout=20,
    )

    assert subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"], cwd=repo, capture_output=True,
    ).returncode != 0
    assert subprocess.run(
        ["git", "symbolic-ref", "HEAD"], cwd=repo, check=True, capture_output=True, text=True,
    ).stdout.strip() == head_before
    assert not (repo / ".git" / "refs" / "heads" / "main").exists()
    assert (repo / "app.py").read_text() == "unborn work\n"


def test_writer_turn_lock_serializes_check_restore(repo):
    from agent_knots.review_checks import writer_tree_turn

    async def writer_then_check():
        async with writer_tree_turn(str(repo)):
            check = asyncio.create_task(asyncio.to_thread(
                run_guarded, "echo check > clean.py", str(repo), timeout=20,
            ))
            await asyncio.sleep(0.05)
            (repo / "clean.py").write_text("writer completed during check wait\n")
        await check

    asyncio.run(writer_then_check())
    assert (repo / "clean.py").read_text() == "writer completed during check wait\n"


def test_writer_turns_in_separate_worktrees_can_run_concurrently(repo, tmp_path):
    from agent_knots.review_checks import writer_tree_turn

    second = tmp_path / "second"
    _git(repo, "worktree", "add", "-q", "-b", "second", str(second))

    async def both_writers():
        async with writer_tree_turn(str(repo)):
            async with writer_tree_turn(str(second)):
                return

    asyncio.run(asyncio.wait_for(both_writers(), timeout=2))
