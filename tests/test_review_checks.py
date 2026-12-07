"""run_check: a reviewer runs tests in the writer's tree, and nothing it
changes there (outside ignored files) survives the call."""

import asyncio
import json
import subprocess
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
    r = run_guarded("mkdir -p .cache && echo c > .cache/x && echo l > run.log", str(repo), timeout=20)
    assert (repo / ".cache" / "x").exists()
    assert (repo / "run.log").exists()
    assert "put_back" not in r


def test_refuses_outside_git(tmp_path):
    r = run_guarded("echo hi", str(tmp_path), timeout=5)
    assert "git working tree" in r["error"]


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
