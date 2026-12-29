"""Tests for review queue metadata and full-file diff context support."""

from __future__ import annotations

import subprocess
import tempfile
import time
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from agent_knots.cockpit.web.auth import load_or_create_token
from agent_knots.cockpit.web.server import create_app
from agent_knots.config import cockpit_token_file
from agent_knots.project.models import Project
from agent_knots.session.manager import SessionManager
from agent_knots.storage import project_store, reset_stores, task_store
from agent_knots.task.models import (
    Priority,
    ProgressEntry,
    ReviewGate,
    Task,
    TaskStatus,
    new_task_id,
)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_KNOTS_HOME", str(tmp_path))
    reset_stores()
    with tempfile.TemporaryDirectory() as sdir:
        yield tmp_path, Path(sdir)
    reset_stores()


@pytest.mark.asyncio
async def test_review_tasks_metadata_and_full_file_diff(env):
    tmp_path, sdir = env
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@local")
    _git(repo, "config", "user.name", "Test")

    # 30-line file so lines 1-5 and 25-30 are far outside default 3-line context around line 15
    original_lines = [f"line_{i:02d} = {i}" for i in range(1, 31)]
    (repo / "sample.py").write_text("\n".join(original_lines) + "\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "init")

    # Branch with an edit only on line 15, plus an unstaged edit on a second file
    _git(repo, "checkout", "-b", "knots/test-full-diff")
    edited_lines = list(original_lines)
    edited_lines[14] = "line_15 = 999  # changed"
    (repo / "sample.py").write_text("\n".join(edited_lines) + "\n")
    _git(repo, "add", "sample.py")
    _git(repo, "commit", "-qm", "edit line 15")
    (repo / "extra.py").write_text("x = 1\n")

    project_store().create(Project(id="p1", name="P1", repository=str(repo), default_branch="main"))
    task = task_store().create(Task(
        id=new_task_id("p1"),
        title="Full diff review test",
        project="p1",
        status=TaskStatus.REVIEW,
        priority=Priority.HIGH,
        review_gate=ReviewGate.MANUAL,
        branch="knots/test-full-diff",
        acceptance_criteria=["Criterion A", "Criterion B"],
        criteria_met=["Criterion A"],
        progress=[ProgressEntry(timestamp=time.time(), caller="swift-owl", entry="Done editing.")],
    ))

    token = load_or_create_token(cockpit_token_file())
    mgr = SessionManager(sdir)
    app = create_app(mgr)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        c.cookies.set("agent-knots-session", token)

        # Queue metadata includes criteria counts, uncommitted flag, and last progress
        tasks_resp = await c.get("/api/review/tasks")
        assert tasks_resp.status_code == 200
        items = tasks_resp.json()["tasks"]
        assert len(items) == 1
        row = items[0]
        assert row["id"] == task.id
        assert row["criteria_total"] == 2
        assert row["criteria_met"] == 1
        assert row["has_uncommitted"] is True
        assert row["last_progress"] == "Done editing."
        assert row["last_author"] == "swift-owl"
        assert row["file_count"] == 2

        # Default diff omits far-away unchanged lines (line_01, line_30)
        compact = await c.get("/api/review/diff", params={"task_id": task.id, "file": "sample.py"})
        assert compact.status_code == 200
        compact_diff = compact.json()["diff"]
        assert "line_15 = 999" in compact_diff
        assert "line_01 = 1" not in compact_diff
        assert "line_30 = 30" not in compact_diff

        # Full diff includes the entire file so UI can expand unchanged context
        full = await c.get("/api/review/diff", params={"task_id": task.id, "file": "sample.py", "full": "true"})
        assert full.status_code == 200
        full_diff = full.json()["diff"]
        assert "line_01 = 1" in full_diff
        assert "line_15 = 999" in full_diff
        assert "line_30 = 30" in full_diff
