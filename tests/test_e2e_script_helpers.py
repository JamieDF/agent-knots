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
