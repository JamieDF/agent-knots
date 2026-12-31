"""Tests for workflow stage entry gates, human Force move override, and on-enter actions."""

from __future__ import annotations

import asyncio
import subprocess
import tempfile
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from agent_knots.cockpit.web.auth import load_or_create_token
from agent_knots.cockpit.web.server import create_app
from agent_knots.config import cockpit_token_file
from agent_knots.project.models import Project
from agent_knots.scheduler.models import Routine, new_routine_id
from agent_knots.session.manager import SessionManager
from agent_knots.storage import project_store, reset_stores, routine_store, task_store
from agent_knots.task.lifecycle import maybe_fire_role_triggers
from agent_knots.task.models import Priority, ReviewGate, Task, TaskStatus, new_task_id
from agent_knots.workflows.gates import StageGateError, evaluate_stage_gates
from agent_knots.workflows.models import StageActions, StageGates
from agent_knots.workflows.store import WorkflowStore


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def _make_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "test@local")
    _git(path, "config", "user.name", "Test")
    (path / "app.py").write_text("x = 1\n")
    _git(path, "add", ".")
    _git(path, "commit", "-qm", "init")
    return path


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_KNOTS_HOME", str(tmp_path))
    monkeypatch.setenv("AGENT_KNOTS_API_KEY", "test-key")
    monkeypatch.setenv("AGENT_KNOTS_MODEL", "gpt-test")
    reset_stores()
    with tempfile.TemporaryDirectory() as sdir:
        yield tmp_path, Path(sdir)
    reset_stores()


def test_stage_gates_criteria_branch_clean_and_test_command(env):
    tmp_path, _ = env
    repo = _make_repo(tmp_path / "repo")
    wt = tmp_path / "wt-feature"
    _git(repo, "worktree", "add", "-b", "knots/feature-1", str(wt), "main")

    # Advance main ahead of the feature branch so branch_up_to_date fails
    (repo / "main_only.txt").write_text("new commit on main\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "advance main")

    # Leave an uncommitted dirty file in the feature worktree
    (wt / "dirty.txt").write_text("uncommitted\n")

    project_store().create(Project(id="p1", name="P1", repository=str(repo), default_branch="main"))

    # Configure Review stage gates on the default workflow
    wf_store = WorkflowStore()
    wf = wf_store.default()
    for st in wf.stages:
        if st.key == "review":
            st.gates = StageGates(
                require_criteria_met=True,
                require_branch_up_to_date=True,
                require_clean_worktree=True,
                test_command="echo FAIL_MSG && exit 1",
                test_timeout_s=30,
            )
    wf_store.update(wf)

    task = task_store().create(Task(
        id=new_task_id("p1"),
        title="Feature 1",
        project="p1",
        status=TaskStatus.IN_PROGRESS,
        priority=Priority.HIGH,
        review_gate=ReviewGate.MANUAL,
        branch="knots/feature-1",
        acceptance_criteria=["Tests pass"],
    ))

    # Dry-run evaluation catches all 4 failing gates
    ev = evaluate_stage_gates(task, "review")
    assert not ev.passed
    failed_keys = {c.key for c in ev.failed_checks}
    assert failed_keys == {
        "require_criteria_met",
        "require_branch_up_to_date",
        "require_clean_worktree",
        "test_command",
    }
    cmd_check = next(c for c in ev.checks if c.key == "test_command")
    assert "FAIL_MSG" in cmd_check.output

    # Agents cannot bypass gates even if force_gates=True is attempted
    with pytest.raises(StageGateError):
        task_store().set_status(task.id, TaskStatus.REVIEW, actor="agent", force_gates=True)

    # Human without force_gates is blocked
    with pytest.raises(StageGateError):
        task_store().set_status(task.id, TaskStatus.REVIEW, actor="human", force_gates=False)

    # Human WITH force_gates succeeds and writes an audit progress entry
    moved = task_store().set_status(task.id, TaskStatus.REVIEW, actor="human", force_gates=True)
    assert moved.status == TaskStatus.REVIEW
    assert any("[gate override]" in p.entry for p in moved.progress)


@pytest.mark.asyncio
async def test_api_stage_gate_409_dry_run_force_move_and_on_enter_actions(env):
    tmp_path, sdir = env
    repo = _make_repo(tmp_path / "repo")
    project_store().create(Project(id="ws1", name="WS1", repository=str(repo), default_branch="main"))

    # Create a routine to trigger on-enter
    rt = routine_store().create(Routine(
        id=new_routine_id(),
        name="Review Ping Routine",
        project_id="ws1",
        command="echo ROUTINE_ON_ENTER_OK",
        agent_mode="none",
        delivery="log_only",
    ))

    token = load_or_create_token(cockpit_token_file())
    mgr = SessionManager(sdir)
    delivered: list[tuple[str, str, str]] = []

    async def fake_deliver(session_id: str, message: str, *, source: str = "user") -> str:
        delivered.append((session_id, message, source))
        return "sent"

    mgr.deliver = fake_deliver
    app = create_app(mgr)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        c.cookies.set("agent-knots-session", token)

        # Configure Review stage with gates + all 3 on-enter actions via PUT /api/workflows/{id}
        wfs = (await c.get("/api/workflows")).json()["workflows"]
        wf = wfs[0]
        for st in wf["stages"]:
            if st["key"] == "review":
                st["gates"] = {
                    "require_criteria_met": True,
                    "require_deps_done": False,
                    "require_branch_up_to_date": False,
                    "require_clean_worktree": False,
                    "test_command": "echo GATE_PASS",
                    "test_timeout_s": 30,
                }
                st["on_enter"] = {
                    "notify_lead": True,
                    "notify_message": "Please inspect before merge.",
                    "shell_command": "echo ON_ENTER_SHELL_RAN",
                    "shell_timeout_s": 30,
                    "routine_id": rt.id,
                }
        saved_wf = await c.put(f"/api/workflows/{wf['id']}", json={
            "name": wf["name"],
            "description": wf["description"],
            "stages": wf["stages"],
            "roles": wf["roles"],
        })
        assert saved_wf.status_code == 200, saved_wf.text

        # Create task with 1 unmet criterion
        task = task_store().create(Task(
            id=new_task_id("ws1"),
            title="API Gated Task",
            project="ws1",
            status=TaskStatus.IN_PROGRESS,
            priority=Priority.MEDIUM,
            acceptance_criteria=["Must pass review check"],
        ))

        # Dry-run endpoint shows criteria failing, test_command passing
        dry = await c.get(f"/api/tasks/{task.id}/gates", params={"status": "review"})
        assert dry.status_code == 200
        dry_data = dry.json()
        assert dry_data["passed"] is False
        by_key = {ch["key"]: ch for ch in dry_data["checks"]}
        assert by_key["require_criteria_met"]["passed"] is False
        assert by_key["test_command"]["passed"] is True

        # Normal PATCH returns HTTP 409 with structured gate_failure
        blocked = await c.patch(f"/api/tasks/{task.id}", json={"status": "review"})
        assert blocked.status_code == 409
        body = blocked.json()
        assert body["gate_failure"]["stage_key"] == "review"
        assert body["gate_failure"]["overridable"] is True

        # PATCH with force_gates=True succeeds and fires all 3 on-enter actions!
        forced = await c.patch(f"/api/tasks/{task.id}", json={"status": "review", "force_gates": True})
        assert forced.status_code == 200, forced.text
        assert forced.json()["status"] == "review"

        # Wait for all 3 background on-enter actions to complete
        for _ in range(40):
            runs_now = routine_store().list_runs(rt.id)
            if runs_now and runs_now[0].status != "running" and delivered:
                break
            await asyncio.sleep(0.1)

        # 1. On-enter shell command logged to task progress
        reloaded = task_store().get(task.id)
        assert reloaded is not None
        assert any("ON_ENTER_SHELL_RAN" in p.entry for p in reloaded.progress), [p.entry for p in reloaded.progress]
        assert any("[gate override]" in p.entry for p in reloaded.progress)

        # 2. On-enter Lead notification delivered with source="workflow"
        assert len(delivered) == 1
        assert delivered[0][2] == "workflow"
        assert "[workflow: Review]" in delivered[0][1]
        assert "Please inspect before merge." in delivered[0][1]

        # 3. On-enter Routine executed and recorded a run with reason="stage:review"
        runs = routine_store().list_runs(rt.id)
        assert len(runs) == 1
        assert runs[0].status == "ok"
        assert runs[0].trigger_reason == "stage:review"
        assert "ROUTINE_ON_ENTER_OK" in runs[0].output

        for s in list(mgr.active):
            await mgr.stop(s.id)


def test_workflow_store_preserves_stage_gates_and_actions(env):
    store = WorkflowStore()
    wf = store.default()
    wf.stages[2].gates = StageGates(require_branch_up_to_date=True, test_command="pytest -q", test_timeout_s=45)
    wf.stages[2].on_enter = StageActions(notify_lead=True, shell_command="echo hi")
    store.update(wf)

    reloaded = store.get(wf.id)
    assert reloaded is not None
    assert reloaded.stages[2].gates.require_branch_up_to_date is True
    assert reloaded.stages[2].gates.test_command == "pytest -q"
    assert reloaded.stages[2].gates.test_timeout_s == 45
    assert reloaded.stages[2].on_enter.notify_lead is True
    assert reloaded.stages[2].on_enter.shell_command == "echo hi"
    # Verify lifecycle hook is safely callable without an event loop
    t = task_store().create(Task(id=new_task_id(""), title="No loop", status=TaskStatus.IN_PROGRESS))
    maybe_fire_role_triggers(None, "open", "in_progress", t)
