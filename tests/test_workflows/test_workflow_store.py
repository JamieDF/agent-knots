"""Several workflows, one per workspace."""

import pytest

from agent_knots.project.models import Project
from agent_knots.storage import project_store, reset_stores
from agent_knots.storage.blobs import KEY_ROLES, set_blob
from agent_knots.workflows.models import DEFAULT_WORKFLOW_ID, Trigger
from agent_knots.workflows.store import WorkflowStore


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_KNOTS_HOME", str(tmp_path))
    reset_stores()
    yield tmp_path
    reset_stores()


def test_first_read_migrates_the_old_global_roles(home):
    set_blob(KEY_ROLES, [{"key": "builder", "name": "Builder", "trigger": "is_started", "enabled": True}])
    [w] = WorkflowStore().list()
    assert w.id == DEFAULT_WORKFLOW_ID and w.name == "Code change"
    assert [(r.key, r.enabled) for r in w.roles] == [("builder", True)]


def test_a_workspace_uses_its_own_workflow_and_falls_back_to_the_default(home):
    store = WorkflowStore()
    bugfix = store.create("Bug fix")
    project_store().create(Project(id="ws", name="ws", workflow=bugfix.id))
    project_store().create(Project(id="plain", name="plain"))
    assert store.for_project("ws").id == bugfix.id
    assert store.for_project("plain").id == DEFAULT_WORKFLOW_ID
    assert store.for_project(None).id == DEFAULT_WORKFLOW_ID
    store.delete(bugfix.id)
    assert store.for_project("ws").id == DEFAULT_WORKFLOW_ID  # dangling id → default


def test_new_workflows_copy_and_get_unique_ids(home):
    store = WorkflowStore()
    a, b = store.create("Bug fix"), store.create("Bug fix")
    assert (a.id, b.id) == ("bug-fix", "bug-fix-2")
    a.roles[0].enabled = True
    store.update(a)
    assert store.get("bug-fix").roles[0].enabled
    assert not store.get("bug-fix-2").roles[0].enabled  # a copy, not shared


def test_required_stages_stay_on_and_the_default_stays(home):
    store = WorkflowStore()
    w = store.default()
    next(s for s in w.stages if s.key == "done").enabled = False
    with pytest.raises(ValueError, match="required"):
        store.update(w)
    with pytest.raises(ValueError, match="default"):
        store.delete(DEFAULT_WORKFLOW_ID)


def test_role_triggers_follow_the_tasks_workspace(home):
    """The Builder fires for a task in a workspace whose workflow enables
    it, and not for one in a workspace on the default (Builder off)."""
    import asyncio

    from agent_knots.task.lifecycle import maybe_fire_role_triggers
    from agent_knots.task.models import Task

    store = WorkflowStore()
    auto = store.create("Auto build")
    next(r for r in auto.roles if r.trigger == Trigger.IS_STARTED).enabled = True
    store.update(auto)
    project_store().create(Project(id="auto", name="auto", workflow=auto.id))
    project_store().create(Project(id="manual", name="manual"))

    started = []

    class Mgr:
        async def start(self, **kw):
            started.append(kw["project_id"])

    async def run():
        for ws in ("auto", "manual"):
            maybe_fire_role_triggers(Mgr(), "open", "in_progress", Task(id=f"T-{ws}", title="t", project=ws))
        await asyncio.sleep(0)

    asyncio.run(run())
    assert started == ["auto"]


def test_a_workflow_saved_with_no_agents_keeps_none(home):
    store = WorkflowStore()
    w = store.create("Just me")
    w.roles = []
    store.update(w)
    reset_stores()
    assert WorkflowStore().get(w.id).roles == []
