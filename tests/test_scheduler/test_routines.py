"""Tests for scheduler store, triggers (cron, once, git_poll), command/agent
execution, Lead/Memory delivery, and REST API."""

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
from agent_knots.events import Event, EventType
from agent_knots.project.models import Project
from agent_knots.scheduler import Routine, new_routine_id
from agent_knots.scheduler.runner import run_routine, tick_due_routines
from agent_knots.session.manager import SessionManager
from agent_knots.storage import memory_store, project_store, reset_stores, routine_store


@pytest.fixture
def env(tmp_path, monkeypatch):
    from agent_knots.session.runtime import set_runtime_type

    monkeypatch.setenv("AGENT_KNOTS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_KNOTS_API_KEY", "sk-fake")
    monkeypatch.setenv("AGENT_KNOTS_MODEL", "fake/model")
    monkeypatch.setenv("AGENT_KNOTS_BASE_URL", "http://fake-does-not-exist.invalid")
    reset_stores()
    set_runtime_type("inprocess")
    with tempfile.TemporaryDirectory() as sdir:
        yield tmp_path, Path(sdir)
    reset_stores()


def _make_repo(path: Path) -> Path:
    path.mkdir()
    for args in (
        ["init", "-q", "-b", "main"],
        ["config", "user.email", "t@example.com"],
        ["config", "user.name", "T"],
    ):
        subprocess.run(["git", *args], cwd=path, check=True)
    (path / "README.md").write_text("v1\n")
    subprocess.run(["git", "add", "."], cwd=path, check=True)
    subprocess.run(["git", "commit", "-qm", "initial"], cwd=path, check=True)
    return path


class TestRoutineExecution:
    @pytest.mark.asyncio
    async def test_command_only_routine_delivers_to_memory_and_lead(self, env):
        tmp_path, sdir = env
        repo = _make_repo(tmp_path / "repo")
        project_store().create(Project(id="ws1", name="WS1", repository=str(repo)))

        mgr = SessionManager(sdir)
        # Stub Lead delivery so we don't call an external LLM.
        delivered_messages: list[tuple[str, str, str]] = []

        async def fake_deliver(session_id: str, message: str, *, source: str = "user") -> str:
            delivered_messages.append((session_id, message, source))
            return "sent"

        mgr.deliver = fake_deliver

        r = routine_store().create(Routine(
            id=new_routine_id(),
            name="Echo check",
            project_id="ws1",
            trigger_kind="cron",
            cron_expr="0 9 * * *",
            command="echo HELLO_ROUTINE",
            agent_mode="none",
            delivery="both",
        ))

        run = await run_routine(mgr, r.id, reason="manual", force=True)
        assert run.status == "ok"
        assert run.command_exit_code == 0
        assert "HELLO_ROUTINE" in run.output
        assert "memory" in run.delivered_to
        assert any(d.startswith("lead:") for d in run.delivered_to)
        assert len(delivered_messages) == 1
        assert delivered_messages[0][2] == "routine"
        assert "[routine: Echo check]" in delivered_messages[0][1]

        # Memory was saved with workspace scope
        mems, _ = memory_store().list(workspace="ws1")
        assert any("HELLO_ROUTINE" in (m.hint + m.summary) for m in mems)

        for s in list(mgr.active):
            await mgr.stop(s.id)

    @pytest.mark.asyncio
    async def test_command_routine_respects_no_sudo_policy(self, env):
        from agent_knots.policies.store import PolicyStore

        tmp_path, sdir = env
        repo = _make_repo(tmp_path / "repo")
        project_store().create(Project(id="ws1", name="WS1", repository=str(repo)))
        PolicyStore().update("no_sudo", enabled=True)
        mgr = SessionManager(sdir)

        r = routine_store().create(Routine(
            id=new_routine_id(),
            name="Bad sudo",
            project_id="ws1",
            command="sudo ls",
            agent_mode="none",
            delivery="log_only",
        ))
        run = await run_routine(mgr, r.id, reason="manual", force=True)
        assert run.status == "error"
        assert "sudo" in run.error.lower()

    @pytest.mark.asyncio
    async def test_one_shot_routine_fires_once_then_disables(self, env):
        _, sdir = env
        mgr = SessionManager(sdir)
        past = time.time() - 5
        r = routine_store().create(Routine(
            id=new_routine_id(),
            name="One time ping",
            trigger_kind="once",
            run_at=past,
            command="echo ONCE_OK",
            agent_mode="none",
            delivery="log_only",
        ))
        runs = await tick_due_routines(mgr)
        assert len(runs) == 1
        assert runs[0].status == "ok"
        assert "ONCE_OK" in runs[0].output

        after = routine_store().get(r.id)
        assert after is not None
        assert after.enabled is False
        assert after.next_run_at is None
        assert await tick_due_routines(mgr) == []

    @pytest.mark.asyncio
    async def test_git_poll_captures_baseline_then_fires_on_new_commit(self, env):
        tmp_path, sdir = env
        repo = _make_repo(tmp_path / "repo")
        project_store().create(Project(id="ws-git", name="Git WS", repository=str(repo)))
        mgr = SessionManager(sdir)

        r = routine_store().create(Routine(
            id=new_routine_id(),
            name="Watch main",
            project_id="ws-git",
            trigger_kind="git_poll",
            poll_interval_minutes=5,
            command="echo COMMIT_SEEN",
            agent_mode="none",
            delivery="log_only",
        ))
        # Make it due now.
        r.next_run_at = time.time() - 1
        routine_store().save(r)

        # First poll: captures baseline SHA, skips firing.
        first = await tick_due_routines(mgr)
        assert len(first) == 1 and first[0].status == "skipped"
        saved = routine_store().get(r.id)
        assert saved is not None and len(saved.last_git_sha) == 40

        # Second poll with no new commits: still skips.
        saved.next_run_at = time.time() - 1
        routine_store().save(saved)
        second = await tick_due_routines(mgr)
        assert len(second) == 1 and second[0].status == "skipped"

        # Add a new commit on main -> next poll fires!
        (repo / "README.md").write_text("v2\n")
        subprocess.run(["git", "add", "."], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-qm", "second commit"], cwd=repo, check=True)

        saved = routine_store().get(r.id)
        saved.next_run_at = time.time() - 1
        routine_store().save(saved)
        third = await tick_due_routines(mgr)
        assert len(third) == 1 and third[0].status == "ok"
        assert "COMMIT_SEEN" in third[0].output

    @pytest.mark.asyncio
    async def test_agent_step_respects_read_only_worktree_and_custom_modes(self, env, monkeypatch):
        tmp_path, sdir = env
        repo = _make_repo(tmp_path / "repo")
        project_store().create(Project(id="ws-ag", name="Agent WS", repository=str(repo)))
        mgr = SessionManager(sdir)

        started_calls: list[dict] = []

        async def fake_start(**kwargs):
            started_calls.append(kwargs)
            from agent_knots.session.manager import Session

            sess = Session(id=f"s-{len(started_calls)}", name=f"r-{len(started_calls)}")
            sess._history.append(Event(type=EventType.MESSAGE, session_id=sess.id, message="Agent summary OK"))
            mgr._sessions[sess.id] = sess
            return sess

        monkeypatch.setattr(mgr, "start", fake_start)

        # Read-only
        r1 = routine_store().create(Routine(
            id=new_routine_id(), name="RO", project_id="ws-ag",
            agent_mode="read_only", prompt="Inspect repo", delivery="log_only",
        ))
        run1 = await run_routine(mgr, r1.id)
        assert run1.status == "ok" and run1.output == "Agent summary OK"
        assert started_calls[-1]["advisory"] is True
        assert "read_file" in started_calls[-1]["allowed_tools"]
        assert "shell_tool" not in started_calls[-1]["allowed_tools"]

        # Worktree
        r2 = routine_store().create(Routine(
            id=new_routine_id(), name="WT", project_id="ws-ag",
            agent_mode="worktree", prompt="Fix lint", delivery="log_only",
        ))
        await run_routine(mgr, r2.id)
        assert started_calls[-1]["advisory"] is False
        assert started_calls[-1]["allowed_tools"] is None

        # Custom with write tool -> gets worktree + expanded aliases
        r3 = routine_store().create(Routine(
            id=new_routine_id(), name="CustomWrite", project_id="ws-ag",
            agent_mode="custom", allowed_tools=["read_file", "shell"],
            prompt="Run custom check", delivery="log_only",
        ))
        await run_routine(mgr, r3.id)
        assert started_calls[-1]["advisory"] is False
        assert "shell_tool" in started_calls[-1]["allowed_tools"]
        assert "read_file" in started_calls[-1]["allowed_tools"]

        # Custom with read-only tools only -> advisory
        r4 = routine_store().create(Routine(
            id=new_routine_id(), name="CustomRO", project_id="ws-ag",
            agent_mode="custom", allowed_tools=["git_log", "think"],
            prompt="Summarize commits", delivery="log_only",
        ))
        await run_routine(mgr, r4.id)
        assert started_calls[-1]["advisory"] is True
        assert started_calls[-1]["allowed_tools"] == ["git_log", "think"]


class TestRoutinesAPI:
    @pytest.mark.asyncio
    async def test_crud_validate_cron_and_manual_run(self, env):
        _, sdir = env
        token = load_or_create_token(cockpit_token_file())
        mgr = SessionManager(sdir)
        app = create_app(mgr)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            c.cookies.set("agent-knots-session", token)

            # Cron validation helper
            valid = await c.post("/api/routines/validate-cron", json={"expr": "0 9 * * 1-5"})
            assert valid.status_code == 200
            assert valid.json()["valid"] is True
            assert len(valid.json()["next_runs"]) == 3

            invalid = await c.post("/api/routines/validate-cron", json={"expr": "not cron"})
            assert invalid.json()["valid"] is False

            # Create
            created = await c.post("/api/routines", json={
                "name": "API Echo",
                "trigger_kind": "cron",
                "cron_expr": "*/30 * * * *",
                "command": "echo API_OK",
                "agent_mode": "none",
                "delivery": "log_only",
            })
            assert created.status_code == 200, created.text
            rid = created.json()["id"]
            assert created.json()["trigger_label"] == "Every 30 minutes"

            # List
            listed = await c.get("/api/routines")
            assert listed.status_code == 200
            assert len(listed.json()["routines"]) == 1
            assert len(listed.json()["tools"]) > 5

            # Patch (disable then re-enable)
            patched = await c.patch(f"/api/routines/{rid}", json={"enabled": False})
            assert patched.status_code == 200
            assert patched.json()["enabled"] is False
            assert patched.json()["next_run_at"] is None

            # Manual run works even when paused
            ran = await c.post(f"/api/routines/{rid}/run")
            assert ran.status_code == 200, ran.text
            assert ran.json()["run"]["status"] == "ok"
            assert "API_OK" in ran.json()["run"]["output"]

            # Runs history
            runs_resp = await c.get(f"/api/routines/{rid}/runs")
            assert runs_resp.status_code == 200
            assert len(runs_resp.json()["runs"]) == 1

            # Delete
            deleted = await c.delete(f"/api/routines/{rid}")
            assert deleted.status_code == 200
            assert (await c.get(f"/api/routines/{rid}")).status_code == 404


def test_lead_routine_tools_create_list_and_update(env):
    from agent_knots.session.lead import (
        LEAD_ALLOWED_TOOLS,
        create_routine,
        list_routines,
        update_routine,
    )

    assert {"list_routines", "create_routine", "update_routine"}.issubset(LEAD_ALLOWED_TOOLS)

    bad = create_routine(name="Bad cron", cron_expr="not valid", prompt="Hi")
    assert "error" in bad

    created = create_routine(
        name="Lead-built digest",
        trigger_kind="cron",
        cron_expr="0 9 * * 1-5",
        agent_mode="read_only",
        prompt="Summarize open tasks",
        delivery="lead",
    )
    assert "error" not in created
    rid = created["id"]

    listed = list_routines()
    assert any(r["id"] == rid and r["name"] == "Lead-built digest" for r in listed["routines"])

    updated = update_routine(rid, enabled=False, delivery="both")
    assert updated["enabled"] is False
    assert updated["delivery"] == "both"
