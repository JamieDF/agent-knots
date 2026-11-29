"""Unit tests for scripts/e2e_playground_agent.py's git checks, which must
find an agent's uncommitted work in its own worktree (not just the main
checkout, where it lived before agents got worktrees)."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "e2e_playground_agent.py"


@pytest.fixture(scope="module")
def script():
    spec = importlib.util.spec_from_file_location("e2e_playground_agent", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.com"],
                 ["config", "user.name", "T"]):
        subprocess.run(["git", *args], cwd=r, check=True)
    (r / "a.ts").write_text("export const a = 1\n")
    subprocess.run(["git", "add", "."], cwd=r, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=r, check=True)
    return r


def _worktree(repo: Path, branch: str) -> Path:
    wt = repo.parent / "wt"
    subprocess.run(["git", "worktree", "add", "-q", "-b", branch, str(wt), "main"], cwd=repo, check=True)
    return wt


def test_uncommitted_work_in_the_agents_worktree_counts(script, repo):
    wt = _worktree(repo, "knots/smoke")
    (wt / "a.ts").write_text("// header\nexport const a = 1\n")
    ok, detail = script.repo_work_vs_main(repo, "knots/smoke")
    assert ok, detail
    assert "wt" in detail


def test_a_new_untracked_file_counts(script, repo):
    wt = _worktree(repo, "knots/new-file")
    (wt / "b.ts").write_text("export const b = 2\n")
    ok, _ = script.repo_work_vs_main(repo, "knots/new-file")
    assert ok


def test_no_work_yet(script, repo):
    _worktree(repo, "knots/empty")
    ok, detail = script.repo_work_vs_main(repo, "knots/empty")
    assert not ok and detail == "no commits or diff yet"


@pytest.mark.asyncio
async def test_verify_wastebin_reads_the_stored_transcript(script, tmp_path, monkeypatch):
    import tempfile

    from agent_knots.session.manager import SessionManager
    from agent_knots.session.runtime import set_runtime_type
    from agent_knots.storage import reset_stores

    monkeypatch.setenv("AGENT_KNOTS_HOME", str(tmp_path / "home"))
    reset_stores()
    set_runtime_type("inprocess")
    with tempfile.TemporaryDirectory() as d:
        mgr = SessionManager(Path(d))
        session = await mgr.start(model="fake/model", api_key="k", base_url="http://fake",
                                  runtime_override="inprocess")
        await mgr.stop(session.id)
    reset_stores()

    script.verify_wastebin(session.id)  # raises SystemExit on failure


def test_verify_wastebin_fails_without_any_history(script, tmp_path, monkeypatch):
    import sqlite3

    from agent_knots.storage import reset_stores, wastebin_store
    from agent_knots.wastebin import WastebinEntry

    monkeypatch.setenv("AGENT_KNOTS_HOME", str(tmp_path / "home"))
    reset_stores()
    wastebin_store().add(WastebinEntry(session_id="s1"))
    reset_stores()
    sqlite3.connect(tmp_path / "home" / "state.db").close()

    with pytest.raises(SystemExit, match="missing history"):
        script.verify_wastebin("s1")
