"""Tests for the agent-facing task tools (task/tools.py).

Mostly covered indirectly via test_store.py (these tools are thin
wrappers over TaskStore), but validate_task_output's wiring into
create_task/update_task is new behavior worth testing directly: before
this, an invalid priority/status raised an uncaught ValueError instead
of returning a structured tool error.
"""

import tempfile
from pathlib import Path

import pytest

from agent_knots.task.tools import (
    create_task,
    log_progress,
    update_task,
    update_task_status,
    validate_task_output,
)


@pytest.fixture(autouse=True)
def tasks_dir(monkeypatch):
    from agent_knots.storage import reset_stores

    with tempfile.TemporaryDirectory() as d:
        monkeypatch.setenv("AGENT_KNOTS_HOME", d)
        reset_stores()
        yield Path(d)
        reset_stores()


class TestValidateTaskOutput:
    def test_valid_data(self):
        result = validate_task_output({"title": "Do the thing", "priority": "high"})
        assert result["valid"]

    def test_empty_title_invalid(self):
        result = validate_task_output({"title": ""})
        assert not result["valid"]
        assert "title" in result["errors"][0]

    def test_non_string_title_invalid(self):
        result = validate_task_output({"title": 123})
        assert not result["valid"]

    def test_invalid_priority(self):
        result = validate_task_output({"priority": "urgentest"})
        assert not result["valid"]
        assert "priority" in result["errors"][0]

    def test_invalid_status(self):
        result = validate_task_output({"status": "kinda-done"})
        assert not result["valid"]
        assert "status" in result["errors"][0]

    def test_empty_data_is_valid(self):
        """No fields to check means nothing to reject."""
        assert validate_task_output({})["valid"]


class TestCreateTaskValidation:
    def test_invalid_priority_returns_error_not_exception(self):
        result = create_task(title="Test", priority="not-a-real-priority")
        assert "error" in result

    def test_empty_title_returns_error(self):
        result = create_task(title="", priority="medium")
        assert "error" in result

    def test_valid_creates_task(self):
        result = create_task(title="Real task", priority="high")
        assert "error" not in result
        assert result["priority"] == "high"


class TestUpdateTaskValidation:
    def test_invalid_priority_returns_error_not_exception(self):
        created = create_task(title="Task to update", priority="medium")
        result = update_task(created["id"], priority="nonsense")
        assert "error" in result

    def test_valid_priority_update_succeeds(self):
        created = create_task(title="Task to update", priority="medium")
        result = update_task(created["id"], priority="urgent")
        assert "error" not in result
        assert result["priority"] == "urgent"

    def test_missing_task_returns_error(self):
        result = update_task("nonexistent-task-id", title="New title")
        assert "error" in result


class TestStatusValidation:
    """update_task_status and log_progress both accept a raw status
    string. update_task_status already converted it to TaskStatus(...)
    inside its own try/except, so it never actually crashed — but
    log_progress built its ProgressEntry (and so called TaskStatus(...))
    *before* its try/except, so an invalid status raised an uncaught
    ValueError instead of the structured {"error": ...} every other
    tool returns. Both now validate through validate_task_output()
    first, closing that gap and making status validation consistent
    with how title/priority are already checked."""

    def test_update_task_status_invalid_status_returns_error(self):
        created = create_task(title="Task", priority="medium")
        result = update_task_status(created["id"], status="not-a-real-status")
        assert "error" in result

    def test_log_progress_invalid_status_returns_error_not_exception(self):
        created = create_task(title="Task", priority="medium")
        result = log_progress(created["id"], entry="did stuff", status="not-a-real-status")
        assert "error" in result

    def test_log_progress_valid_status_succeeds(self):
        created = create_task(title="Task", priority="medium")
        result = log_progress(created["id"], entry="did stuff", status="in_progress")
        assert "error" not in result
        assert result["progress_entries"] == 1


@pytest.mark.asyncio
async def test_a_lead_creating_a_task_is_recorded_as_the_lead(tmp_path, monkeypatch):
    """The Tasks list filters on who made a task; the lead's create_task
    used to record "user"."""
    from types import SimpleNamespace

    from agent_knots.storage import reset_stores, task_store
    from agent_knots.task.tools import make_session_aware_task_tools

    monkeypatch.setenv("AGENT_KNOTS_HOME", str(tmp_path))
    reset_stores()

    class Mgr:
        def __init__(self, role):
            self.s = SimpleNamespace(role=role, name="quiet-heron")
        def get(self, _sid):
            return self.s
        def maybe_adopt_task(self, *_a):
            pass

    for role, expected in (("lead", "lead"), ("", "agent:quiet-heron")):
        tools = {t.__name__: t for t in make_session_aware_task_tools(Mgr(role), "sid", "")}
        result = tools["create_task"](title=f"made by {role or 'agent'}")
        assert task_store().get(result["id"]).created_by == expected


@pytest.mark.asyncio
async def test_an_agent_splitting_work_links_the_new_task_to_its_own(tmp_path, monkeypatch):
    """A worker's create_task records its own task as the parent, and its
    mark_criterion_met records which agent met the criterion."""
    from types import SimpleNamespace

    from agent_knots.storage import reset_stores, task_store
    from agent_knots.task.tools import make_session_aware_task_tools

    monkeypatch.setenv("AGENT_KNOTS_HOME", str(tmp_path))
    reset_stores()
    store = task_store()
    from agent_knots.task.models import Task
    own = store.create(Task(id="own-task", title="Own", acceptance_criteria=["Works"]))

    class Mgr:
        def __init__(self, role):
            self.s = SimpleNamespace(role=role, name="quiet-heron", task_id=own.id)
        def get(self, _sid):
            return self.s
        def maybe_adopt_task(self, *_a):
            pass

    worker = {t.__name__: t for t in make_session_aware_task_tools(Mgr(""), "sid", "")}
    child = worker["create_task"](title="Split off")
    assert store.get(child["id"]).parent == own.id
    worker["mark_criterion_met"](own.id, "Works")
    assert store.get(own.id).criteria_met_by["Works"]["by"] == "agent:quiet-heron"

    lead = {t.__name__: t for t in make_session_aware_task_tools(Mgr("lead"), "sid", "")}
    assert store.get(lead["create_task"](title="From lead")["id"]).parent == ""
