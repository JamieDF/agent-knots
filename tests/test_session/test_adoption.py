from __future__ import annotations

import tempfile
from copy import deepcopy
from pathlib import Path

import pytest
from strands.models.routing.router import ModelRouter

from agent_knots import metrics, runs
from agent_knots.session.context import LateCompaction
from agent_knots.session.manager import SessionManager
from agent_knots.session.subagents import final_text
from agent_knots.settings import AgentSettings, ProviderProfile, Settings
from agent_knots.settings import save as save_settings
from agent_knots.storage import reset_stores, task_store
from agent_knots.task.models import Task, TaskStatus, new_task_id
from tests.test_leaner_runs import ScriptedModel, big_tool
from tests.test_session.test_routing_spike import FailingModel, fallback_model


@pytest.fixture
def home(tmp_path, monkeypatch):
    from agent_knots.session.runtime import set_runtime_type

    monkeypatch.setenv("AGENT_KNOTS_HOME", str(tmp_path))
    monkeypatch.setenv("AGENT_KNOTS_MODEL", "primary/model")
    monkeypatch.setenv("AGENT_KNOTS_API_KEY", "k1")
    monkeypatch.setenv("AGENT_KNOTS_BASE_URL", "http://primary")
    reset_stores()
    set_runtime_type("inprocess")
    yield tmp_path
    reset_stores()


@pytest.fixture
def sessions_dir():
    with tempfile.TemporaryDirectory() as directory:
        yield Path(directory)


def _profiles() -> None:
    save_settings(Settings(
        agent=AgentSettings(default_model="primary/model", api_key="k1", base_url="http://primary"),
        providers=[
            ProviderProfile(name="primary", model="primary/model", api_key="k1", base_url="http://primary"),
            ProviderProfile(name="fallback", model="fallback/model", api_key="k2", base_url="http://fallback"),
        ],
        default_provider="primary",
    ))


def _models(monkeypatch, primary, fallback=None) -> None:
    models = {"primary/model": primary}
    if fallback is not None:
        models["fallback/model"] = fallback
    monkeypatch.setattr(
        SessionManager,
        "_build_model_instance",
        staticmethod(lambda provider, **kwargs: models[provider.model]),
    )


def _context_windows(monkeypatch, **windows: int) -> None:
    monkeypatch.setattr(
        runs,
        "context_tokens",
        lambda model, *args: (windows.get(model, 8000), "set"),
    )


def _primary(model: ScriptedModel) -> ScriptedModel:
    model.config["model_id"] = "primary/model"
    return model


def _fallback(model: ScriptedModel) -> ScriptedModel:
    model.config["model_id"] = "fallback/model"
    return model


@pytest.mark.asyncio
async def test_sessions_keep_current_defaults(home, sessions_dir, monkeypatch):
    _context_windows(monkeypatch)
    _models(monkeypatch, _primary(ScriptedModel(calls=0, context=8000)))
    mgr = SessionManager(sessions_dir)
    session = await mgr.start(runtime_override="inprocess")

    try:
        assert session._agent._model_router is None
        assert session._agent.context_manager is None
        assert isinstance(session._agent.conversation_manager, LateCompaction)
    finally:
        await mgr.stop(session.id)


@pytest.mark.asyncio
async def test_opt_in_router_fails_over_inside_a_session(home, sessions_dir, monkeypatch):
    _profiles()
    runs.save(runs.from_dict({
        "failover_provider": "fallback",
        "retry_attempts": 1,
        "models": {
            "primary/model": {"input_price": 1},
            "fallback/model": {"input_price": 2},
        },
    }))
    recorded = []
    monkeypatch.setattr(metrics, "record_model_call", recorded.append)
    _context_windows(monkeypatch)
    primary = _primary(FailingModel(context=8000))
    fallback = _fallback(fallback_model(context=8000))
    _models(monkeypatch, primary, fallback)
    mgr = SessionManager(sessions_dir)
    session = await mgr.start(runtime_override="inprocess")

    try:
        assert isinstance(session._agent._model_router, ModelRouter)
        await mgr._run_agent(session, session._agent, "hello")
        assert primary.attempts == 1
        assert len(fallback.seen) == 1
        assert final_text(session) == "All done."
        assert recorded[-1].model == "fallback/model"
        assert recorded[-1].cost_usd == runs.cost_usd(
            "fallback/model",
            recorded[-1].input_tokens,
            recorded[-1].output_tokens,
            recorded[-1].cached_tokens,
        )
    finally:
        await mgr.stop(session.id)


@pytest.mark.asyncio
async def test_opt_in_context_archive_survives_resume(home, sessions_dir, monkeypatch):
    runs.save(runs.from_dict({
        "context_offload": True,
        "tool_output_chars": 1000,
        "retry_attempts": 1,
    }))
    _context_windows(monkeypatch)
    _models(monkeypatch, _primary(ScriptedModel(calls=1, context=8000)))
    mgr = SessionManager(sessions_dir)
    session = await mgr.start(tools=[big_tool], runtime_override="inprocess")

    await mgr._run_agent(session, session._agent, "BRIEF: keep this brief.")
    offloaded = [
        item
        for message in session._agent.messages
        for block in message["content"]
        for item in block.get("toolResult", {}).get("content", [])
        if "offloaded" in item
    ]
    assert len(offloaded) == 1
    ref = offloaded[0]["offloaded"]["ref"]
    messages = deepcopy(session._agent.messages)
    session_id = session.id
    await mgr.stop(session_id)

    resumed = await mgr.start(
        resume_id=session_id,
        resume_name="resumed",
        resume_messages=messages,
        runtime_override="inprocess",
    )
    try:
        archive = resumed._agent.context_manager.archive
        keys = await archive.keys_of(ref)
        assert keys, ref
        original = await archive.retrieve(keys[0])
        assert original["text"].startswith("result 0:")
        assert "BRIEF: keep this brief." in resumed._agent.messages[0]["content"][0]["text"]
    finally:
        await mgr.stop(resumed.id)


@pytest.mark.asyncio
async def test_router_mismatch_fails_before_task_start(home, sessions_dir, monkeypatch):
    _profiles()
    runs.save(runs.from_dict({"failover_provider": "fallback"}))
    _context_windows(monkeypatch, **{"primary/model": 8000, "fallback/model": 4000})
    _models(
        monkeypatch,
        _primary(FailingModel(context=8000)),
        _fallback(fallback_model(context=4000)),
    )
    task = Task(id=new_task_id(), title="Task", status=TaskStatus.OPEN)
    task_store().create(task)
    mgr = SessionManager(sessions_dir)

    with pytest.raises(ValueError, match="matching context windows"):
        await mgr.start(task_id=task.id, task_description="go", runtime_override="inprocess")

    assert task_store().get(task.id).status == TaskStatus.OPEN
    assert not mgr.active
