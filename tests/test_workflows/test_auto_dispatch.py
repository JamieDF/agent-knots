"""Tests for automatic task queue dispatching (Good to go + workspace capacity)."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agent_knots.cockpit.web.server import create_app
from agent_knots.project.models import Project
from agent_knots.storage import project_store, task_store
from agent_knots.task.models import Priority, Task, TaskStatus
from agent_knots.task.tools import create_task as create_task_tool
from agent_knots.task.tools import update_task as update_task_tool
from agent_knots.workflows.dispatcher import (
    count_active_workspace_writers,
    dispatch_all_workspaces,
    dispatch_workspace,
)
from agent_knots.workflows.models import StageGates
from agent_knots.workflows.store import WorkflowStore


@dataclass
class _FakeSession:
    id: str
    project_id: str | None = None
    task_id: str | None = None
    advisory: bool = False
    role: str = ""
    mode: str = "agent"
    name: str = "fake-worker"
    running: bool = True
    _last_error: str = ""


class _FakeSessionManager:
    """Minimal SessionManager stand-in for deterministic auto-dispatch tests."""

    def __init__(self, *, fail_on_start: bool = False) -> None:
        self.active: list[_FakeSession] = []
        self.started: list[dict[str, Any]] = []
        self.fail_on_start = fail_on_start
        self.vault = None
        self._counter = 0

    async def start(self, **kwargs: Any) -> _FakeSession:
        if self.fail_on_start:
            raise RuntimeError("No API key configured")
        self._counter += 1
        self.started.append(kwargs)
        sess = _FakeSession(
            id=f"sess-{self._counter}",
            project_id=kwargs.get("project_id"),
            task_id=kwargs.get("task_id"),
            advisory=bool(kwargs.get("advisory", False)),
            role=kwargs.get("role", ""),
            mode=kwargs.get("mode", "agent"),
            name=f"worker-{self._counter}",
        )
        self.active.append(sess)
        return sess

    async def set_autonomous(self, session_id: str, on: bool) -> None:
        for s in self.active:
            if s.id == session_id:
                s.running = on

    async def stop(self, session_id: str) -> None:
        self.active = [s for s in self.active if s.id != session_id]

    async def deliver(self, session_id: str, message: str, source: str = "user") -> str:
        return "delivered"


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    home = tmp_path / "ak-home"
    home.mkdir()
    monkeypatch.setenv("AGENT_KNOTS_HOME", str(home))
    monkeypatch.setenv("AGENT_KNOTS_API_KEY", "test-key")
    monkeypatch.setenv("AGENT_KNOTS_MODEL", "openai/test-model")
    from agent_knots.storage import reset_stores

    reset_stores()
    yield tmp_path
    reset_stores()


def _make_workspace(
    ws_id: str,
    *,
    auto_assign: bool = True,
    max_concurrent: int = 2,
    repo: str = "",
    archived: bool = False,
) -> Project:
    ws = Project(
        id=ws_id,
        name=ws_id,
        repository=repo,
        auto_assign=auto_assign,
        max_concurrent=max_concurrent,
        archived=archived,
    )
    project_store().create(ws)
    return ws


def _make_task(
    task_id: str,
    project: str,
    *,
    status: TaskStatus = TaskStatus.OPEN,
    priority: Priority = Priority.MEDIUM,
    auto_dispatch: bool = True,
    dependencies: list[str] | None = None,
    created_at_offset: float = 0.0,
) -> Task:
    t = Task(
        id=task_id,
        title=f"Task {task_id}",
        project=project,
        status=status,
        priority=priority,
        auto_dispatch=auto_dispatch,
        dependencies=list(dependencies or []),
    )
    task_store().create(t)
    if created_at_offset:
        t.created_at = time.time() + created_at_offset
        task_store().update(t)
    return t


def test_opt_in_workspace_and_task_flags(isolated_env):
    _make_workspace("ws-off", auto_assign=False, max_concurrent=2)
    _make_workspace("ws-on", auto_assign=True, max_concurrent=2)

    _make_task("T-off", "ws-off", status=TaskStatus.OPEN, auto_dispatch=True)
    _make_task("T-manual", "ws-on", status=TaskStatus.OPEN, auto_dispatch=False)
    _make_task("T-draft", "ws-on", status=TaskStatus.DRAFT, auto_dispatch=True)
    _make_task("T-ready", "ws-on", status=TaskStatus.OPEN, auto_dispatch=True)

    sm = _FakeSessionManager()
    started = asyncio.run(dispatch_all_workspaces(sm))

    assert started == ["T-ready"]
    assert task_store().get("T-off").status == TaskStatus.OPEN
    assert task_store().get("T-manual").status == TaskStatus.OPEN
    assert task_store().get("T-draft").status == TaskStatus.DRAFT
    assert task_store().get("T-ready").status == TaskStatus.IN_PROGRESS
    assert len(sm.started) == 1
    assert sm.started[0]["task_id"] == "T-ready"
    assert sm.started[0]["project_id"] == "ws-on"


def test_priority_fifo_and_capacity_cap(isolated_env):
    _make_workspace("ws-cap", auto_assign=True, max_concurrent=2)

    _make_task("T-low", "ws-cap", priority=Priority.LOW, created_at_offset=-100)
    _make_task("T-med-old", "ws-cap", priority=Priority.MEDIUM, created_at_offset=-50)
    _make_task("T-med-new", "ws-cap", priority=Priority.MEDIUM, created_at_offset=-10)
    _make_task("T-urgent", "ws-cap", priority=Priority.URGENT, created_at_offset=-5)

    sm = _FakeSessionManager()
    # Lead and advisory sessions must NOT consume worker capacity slots.
    sm.active.append(_FakeSession(id="lead-1", project_id="ws-cap", role="lead", advisory=True))
    sm.active.append(_FakeSession(id="rev-1", project_id="ws-cap", role="reviewer", advisory=True))

    first = asyncio.run(dispatch_workspace(sm, "ws-cap"))
    assert first == ["T-urgent", "T-med-old"]

    # Capacity is now full (2 active writers); a second pass starts nothing.
    second = asyncio.run(dispatch_workspace(sm, "ws-cap"))
    assert second == []
    assert task_store().get("T-med-new").status == TaskStatus.OPEN

    # Moving T-urgent to Review pauses its writer and frees its capacity slot.
    task_store().set_status("T-urgent", TaskStatus.REVIEW, actor="agent")
    active_writers, occupied = count_active_workspace_writers(sm, "ws-cap")
    assert active_writers == 1
    assert "T-urgent" in occupied

    third = asyncio.run(dispatch_workspace(sm, "ws-cap"))
    assert third == ["T-med-new"]
    assert task_store().get("T-med-new").status == TaskStatus.IN_PROGRESS
    assert task_store().get("T-low").status == TaskStatus.OPEN


def test_dependencies_and_stage_gates_respected(isolated_env):
    repo = isolated_env / "repo"
    repo.mkdir()
    _make_workspace("ws-gated", auto_assign=True, max_concurrent=2, repo=str(repo))

    # Add a failing test_command gate on in_progress unless marker file exists.
    wf_store = WorkflowStore()
    wf = wf_store.default()
    for st in wf.stages:
        if st.key == "in_progress":
            st.gates = StageGates(test_command="test -f ready.flag")
    wf_store.update(wf)

    _make_task("T-dep", "ws-gated", status=TaskStatus.OPEN, auto_dispatch=False)
    _make_task("T-blocked", "ws-gated", status=TaskStatus.OPEN, auto_dispatch=True, dependencies=["T-dep"])
    _make_task("T-gate-fail", "ws-gated", status=TaskStatus.OPEN, auto_dispatch=True)

    sm = _FakeSessionManager()
    # Gate fails -> neither starts.
    assert asyncio.run(dispatch_workspace(sm, "ws-gated")) == []

    # Satisfy gate -> T-gate-fail starts, T-blocked still waits on T-dep.
    (repo / "ready.flag").write_text("ok\n")
    assert asyncio.run(dispatch_workspace(sm, "ws-gated")) == ["T-gate-fail"]
    assert task_store().get("T-blocked").status == TaskStatus.OPEN

    # Finish T-dep -> T-blocked can now dispatch.
    t_dep = task_store().get("T-dep")
    t_dep.status = TaskStatus.DONE
    task_store().update(t_dep)
    assert asyncio.run(dispatch_workspace(sm, "ws-gated")) == ["T-blocked"]


def test_uses_enabled_builder_role_when_configured(isolated_env):
    _make_workspace("ws-builder", auto_assign=True, max_concurrent=1)

    wf_store = WorkflowStore()
    wf = wf_store.default()
    for r in wf.roles:
        if r.key == "builder":
            r.enabled = True
    wf_store.update(wf)

    _make_task("T-build", "ws-builder", status=TaskStatus.OPEN, auto_dispatch=True)

    sm = _FakeSessionManager()
    assert asyncio.run(dispatch_workspace(sm, "ws-builder")) == ["T-build"]
    assert len(sm.started) == 1
    assert sm.started[0]["role"] == "builder"
    assert "(Builder)" in sm.started[0]["task_description"]


def test_rolls_back_to_open_when_session_start_fails(isolated_env):
    _make_workspace("ws-fail", auto_assign=True, max_concurrent=1)
    _make_task("T-fail", "ws-fail", status=TaskStatus.OPEN, auto_dispatch=True)

    sm = _FakeSessionManager(fail_on_start=True)
    assert asyncio.run(dispatch_workspace(sm, "ws-fail")) == []
    assert task_store().get("T-fail").status == TaskStatus.OPEN


def test_task_tools_and_api_support_auto_dispatch(isolated_env):
    _make_workspace("ws-api", auto_assign=True, max_concurrent=1)
    sm = _FakeSessionManager()
    app = create_app(sm)

    # Tool layer: auto_dispatch=True defaults status to 'open' when omitted.
    created_via_tool = create_task_tool(title="Tool ready task", auto_dispatch=True)
    assert created_via_tool["auto_dispatch"] is True
    assert created_via_tool["status"] == "open"
    updated_via_tool = update_task_tool(task_id=created_via_tool["id"], auto_dispatch=False)
    assert updated_via_tool["auto_dispatch"] is False

    # HTTP API layer.
    from agent_knots.cockpit.web.auth import Auth
    from agent_knots.config import cockpit_token_file

    token = Auth(cockpit_token_file()).token
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        # Turn workspace off first so we test explicit POST /dispatch cleanly.
        res = client.patch(
            "/api/workspaces/ws-api",
            json={"auto_assign": False, "max_concurrent": 3},
            headers=headers,
        )
        assert res.status_code == 200

        res = client.post(
            "/api/tasks",
            json={
                "title": "API queued task",
                "project": "ws-api",
                "status": "open",
                "auto_dispatch": True,
            },
            headers=headers,
        )
        assert res.status_code == 200
        tid = res.json()["id"]
        assert res.json()["auto_dispatch"] is True

        # Summary endpoint also exposes auto_dispatch.
        listed = client.get("/api/tasks?project=ws-api", headers=headers).json()["tasks"]
        row = next(x for x in listed if x["id"] == tid)
        assert row["auto_dispatch"] is True

        # Workspace off -> explicit dispatch starts nothing.
        disp_off = client.post("/api/workspaces/ws-api/dispatch", headers=headers).json()
        assert disp_off["dispatched"] == []

        # Enable auto_assign -> picks up the ready task.
        client.patch("/api/workspaces/ws-api", json={"auto_assign": True}, headers=headers)
        # Wait briefly for scheduled dispatch or call explicit dispatch (idempotent).
        client.post("/api/workspaces/ws-api/dispatch", headers=headers)
        task_after = client.get(f"/api/tasks/{tid}", headers=headers).json()
        assert task_after["status"] == "in_progress"
