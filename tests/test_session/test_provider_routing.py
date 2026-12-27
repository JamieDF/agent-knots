"""Settings → Models: the environment's provider beside saved ones, who
runs what (lead / spawned agents), and what happens when a provider is
offline as an agent starts."""

import tempfile
from pathlib import Path

import pytest

from agent_knots import provider as provider_module
from agent_knots.session.manager import SessionManager
from agent_knots.settings import AgentSettings, ProviderProfile, Settings
from agent_knots.settings import save as save_settings

ENV = {"AGENT_KNOTS_MODEL": "env/model", "AGENT_KNOTS_API_KEY": "env-key", "AGENT_KNOTS_BASE_URL": "http://env"}


@pytest.fixture
def home(tmp_path, monkeypatch):
    from agent_knots.session.runtime import set_runtime_type
    from agent_knots.storage import reset_stores

    monkeypatch.setenv("AGENT_KNOTS_HOME", str(tmp_path))
    for var in ENV:
        monkeypatch.delenv(var, raising=False)
    reset_stores()
    set_runtime_type("inprocess")
    yield tmp_path
    reset_stores()


@pytest.fixture
def sessions_dir():
    with tempfile.TemporaryDirectory() as d:
        yield Path(d)


def _two_profiles(**extra):
    save_settings(Settings(
        agent=AgentSettings(default_model="p/model", api_key="k1", base_url="http://p"),
        providers=[
            ProviderProfile(name="primary", model="p/model", api_key="k1", base_url="http://p"),
            ProviderProfile(name="secondary", model="s/model", api_key="k2", base_url="http://s"),
        ],
        **extra,
    ))


class TestEnvironmentProvider:
    def test_a_saved_default_outranks_the_environment(self, home, monkeypatch):
        for k, v in ENV.items():
            monkeypatch.setenv(k, v)
        _two_profiles()
        # No saved default picked: the environment wins, as before.
        assert provider_module.resolve_provider().model == "env/model"
        _two_profiles(default_provider="primary")
        assert provider_module.resolve_provider().model == "p/model"
        _two_profiles(default_provider="environment")
        assert provider_module.resolve_provider().model == "env/model"

    def test_environment_is_a_named_provider(self, home, monkeypatch):
        assert provider_module.resolve_provider_profile("environment") is None
        for k, v in ENV.items():
            monkeypatch.setenv(k, v)
        cfg = provider_module.resolve_provider_profile("environment")
        assert (cfg.model, cfg.api_key, cfg.base_url) == ("env/model", "env-key", "http://env")

    def test_health_lists_the_environment_beside_saved_profiles(self, home, monkeypatch):
        from agent_knots.cockpit.web.routes.models import configured_providers

        for k, v in ENV.items():
            monkeypatch.setenv(k, v)
        _two_profiles(default_provider="secondary")
        names = [(p["name"], p["is_default"]) for p in configured_providers()]
        assert names == [("secondary", True), ("primary", False), ("environment", False)]


class TestWhoRunsWhat:
    @pytest.mark.asyncio
    async def test_lead_and_agents_each_use_their_routed_provider(self, home, sessions_dir):
        _two_profiles(default_provider="primary", lead_provider="secondary", agent_provider="primary")
        mgr = SessionManager(sessions_dir)
        lead = await mgr.start(role="lead", runtime_override="inprocess")
        agent = await mgr.start(runtime_override="inprocess")
        assert (lead.model, lead.provider_name) == ("s/model", "secondary")
        assert (agent.model, agent.provider_name) == ("p/model", "primary")
        await mgr.stop(lead.id)
        await mgr.stop(agent.id)

    @pytest.mark.asyncio
    async def test_a_workspace_provider_outranks_the_agents_routing(self, home, sessions_dir):
        from agent_knots.project.models import Project
        from agent_knots.storage import project_store

        _two_profiles(default_provider="primary", agent_provider="primary")
        project_store().create(Project(id="ws1", name="WS", provider="secondary"))
        assert SessionManager._routed_provider_name("", "ws1") == "secondary"
        assert SessionManager._resolve_provider_for_session("", "ws1")[0] == "s/model"

    @pytest.mark.asyncio
    async def test_per_role_model_overrides_reuse_one_provider_key(self, home, sessions_dir):
        _two_profiles(
            default_provider="primary",
            lead_provider="primary",
            lead_model="deepseek-reasoner",
            agent_provider="",
            agent_model="deepseek-coder",
        )
        mgr = SessionManager(sessions_dir)
        lead = await mgr.start(role="lead", runtime_override="inprocess")
        agent = await mgr.start(runtime_override="inprocess")
        try:
            assert (lead.model, lead.provider_name) == ("deepseek-reasoner", "primary")
            assert (agent.model, agent.provider_name) == ("deepseek-coder", "primary")
        finally:
            await mgr.stop(lead.id)
            await mgr.stop(agent.id)

    @pytest.mark.asyncio
    async def test_local_loopback_provider_starts_without_api_key(self, home, sessions_dir):
        save_settings(Settings(
            agent=AgentSettings(default_model="llama3", api_key="", base_url="http://localhost:11434/v1"),
            providers=[
                ProviderProfile(name="ollama", model="llama3", api_key="", base_url="http://localhost:11434/v1"),
            ],
            default_provider="ollama",
        ))
        assert provider_module.resolve_provider().is_configured is True
        mgr = SessionManager(sessions_dir)
        s = await mgr.start(runtime_override="inprocess")
        try:
            assert s.model == "llama3"
            assert s._agent.model.client_args["api_key"] == "local"
            assert s._agent.model.client_args["base_url"] == "http://localhost:11434/v1"
        finally:
            await mgr.stop(s.id)

    def test_structured_list_delta_content_flattens_thinking_and_text(self):
        """Regression: Mistral's native /v1 endpoint streams list-typed
        delta.content blocks (thinking + text), which previously crashed
        Strands' streaming accumulator with
        `TypeError: can only concatenate str (not "list") to str`."""
        from types import SimpleNamespace

        from strands.event_loop.streaming import handle_content_block_delta

        from agent_knots.session.manager import _build_compatible_openai_model

        model = _build_compatible_openai_model(model_id="mistral-5-flash")
        deferred: list[tuple[str, str]] = []
        raw_list = [
            {"type": "thinking", "thinking": [{"type": "text", "text": "Plan first. "}]},
            {"type": "text", "text": "Hello!"},
        ]
        chunks, data_type = model._stream_text_content("text", raw_list, None, deferred)
        assert data_type == "text"

        state: dict = {"text": "", "current_tool_use": {}}
        for chunk in chunks:
            if "contentBlockDelta" in chunk:
                state, _ = handle_content_block_delta(chunk["contentBlockDelta"], state)
        assert state["reasoningText"] == "Plan first. "
        assert state["text"] == "Hello!"

        # Non-streaming response with list content also normalizes cleanly.
        resp = SimpleNamespace(
            choices=[SimpleNamespace(
                message=SimpleNamespace(content=raw_list, tool_calls=None),
                finish_reason="stop",
            )],
            usage=None,
        )
        non_stream_chunks = model._format_non_streaming_response(resp)
        deltas = [c["contentBlockDelta"]["delta"] for c in non_stream_chunks if "contentBlockDelta" in c]
        assert deltas == [
            {"reasoningContent": {"text": "Plan first. "}},
            {"text": "Hello!"},
        ]


class TestHelperModel:
    @pytest.mark.asyncio
    async def test_lead_and_subagent_use_the_configured_helper(self, home, sessions_dir):
        from agent_knots import runs

        _two_profiles(default_provider="primary")
        runs.save(runs.from_dict({"compaction_provider": "secondary"}))
        mgr = SessionManager(sessions_dir)
        lead = await mgr.start(role="lead", runtime_override="inprocess")
        child = await mgr.start(parent_id=lead.id, runtime_override="inprocess")

        try:
            for session in (lead, child):
                manager = session._agent.conversation_manager
                assert manager._summary_model is not None
                assert manager._summary_model.config["model_id"] == "s/model"
        finally:
            await mgr.stop(child.id)
            await mgr.stop(lead.id)

    @pytest.mark.asyncio
    async def test_mistral_helper_ignores_shared_retention(self, home, sessions_dir, monkeypatch):
        from agent_knots import runs

        save_settings(Settings(
            agent=AgentSettings(default_model="p/model", api_key="k1", base_url="http://p"),
            providers=[
                ProviderProfile(name="primary", model="p/model", api_key="k1", base_url="http://p"),
                ProviderProfile(
                    name="mistral", model="mistral-5-0-nano", api_key="k2",
                    base_url="https://api.mistral.ai/v1",
                ),
            ],
            default_provider="primary",
        ))
        runs.save(runs.from_dict({
            "compaction_provider": "mistral",
            "prompt_cache": True,
            "prompt_cache_retention": "24h",
        }))
        monkeypatch.setattr(runs, "context_tokens", lambda *a, **k: (32768, "test"))
        mgr = SessionManager(sessions_dir)
        session = await mgr.start(runtime_override="inprocess")

        try:
            manager = session._agent.conversation_manager
            assert session.model == "p/model"
            assert session._agent.model.config["cache_config"].ttl == "24h"
            assert manager._summary_model.config["model_id"] == "mistral-5-0-nano"
            assert manager._summary_model.config["cache_config"].ttl is None
        finally:
            await mgr.stop(session.id)

    @pytest.mark.asyncio
    async def test_empty_helper_selection_keeps_the_main_model_fallback(self, home, sessions_dir):
        from agent_knots import runs

        _two_profiles(default_provider="primary")
        runs.save(runs.from_dict({"compaction_provider": ""}))
        mgr = SessionManager(sessions_dir)
        session = await mgr.start(runtime_override="inprocess")

        try:
            assert session._agent.conversation_manager._summary_model is None
        finally:
            await mgr.stop(session.id)

    def test_memory_and_knowledge_inherit_global_helper_model_when_unset(self, home):
        from agent_knots import runs
        from agent_knots.memory import llm

        _two_profiles(default_provider="primary")
        runs.save(runs.from_dict({"compaction_provider": "secondary"}))

        # No explicit override -> inherits Helper model (secondary).
        inherited = llm.provider_for("")
        assert inherited is not None
        assert inherited.model == "s/model"

        # Explicit override still wins over Helper model.
        override = llm.provider_for("primary")
        assert override is not None
        assert override.model == "p/model"

        # Empty Helper model -> falls back to main default (primary).
        runs.save(runs.from_dict({"compaction_provider": ""}))
        fallback = llm.provider_for("")
        assert fallback is not None
        assert fallback.model == "p/model"


class TestReliabilitySettings:
    @pytest.mark.asyncio
    async def test_each_session_gets_a_fresh_configured_retry_strategy(self, home, sessions_dir):
        from agent_knots import runs

        _two_profiles(default_provider="primary")
        runs.save(runs.from_dict({
            "retry_attempts": 2,
            "retry_initial_delay_s": 3,
            "retry_max_delay_s": 9,
            "retry_jitter": "full",
        }))
        mgr = SessionManager(sessions_dir)
        first = await mgr.start(runtime_override="inprocess")
        second = await mgr.start(runtime_override="inprocess")

        try:
            first_retry = first._agent._retry_strategy
            second_retry = second._agent._retry_strategy
            assert first_retry is not second_retry
            assert first_retry._max_attempts == 2
            assert second_retry._max_attempts == 2
            assert first_retry._backoff._base_delay == 3
            assert first_retry._backoff._max_delay == 9
            assert first_retry._backoff._jitter == "full"
        finally:
            await mgr.stop(first.id)
            await mgr.stop(second.id)


class TestOfflinePolicy:
    def _health(self, monkeypatch, states):
        from agent_knots.cockpit.web.routes import models

        async def fake(force=False):
            return [{"name": n, "state": st} for n, st in states.items()]
        monkeypatch.setattr(models, "check_models", fake)

    @pytest.mark.asyncio
    async def test_try_starts_anyway(self, home, sessions_dir, monkeypatch):
        _two_profiles(default_provider="primary")
        self._health(monkeypatch, {"primary": "offline", "secondary": "online"})
        mgr = SessionManager(sessions_dir)
        s = await mgr.start(runtime_override="inprocess")
        assert s.provider_name == "primary"
        await mgr.stop(s.id)

    @pytest.mark.asyncio
    async def test_fallback_starts_on_one_that_is_online(self, home, sessions_dir, monkeypatch):
        _two_profiles(default_provider="primary", offline_policy="fallback")
        self._health(monkeypatch, {"primary": "offline", "secondary": "online"})
        mgr = SessionManager(sessions_dir)
        s = await mgr.start(runtime_override="inprocess")
        assert (s.provider_name, s.model) == ("secondary", "s/model")
        await mgr.stop(s.id)

    @pytest.mark.asyncio
    async def test_stop_refuses_to_start(self, home, sessions_dir, monkeypatch):
        _two_profiles(default_provider="primary", offline_policy="stop")
        self._health(monkeypatch, {"primary": "offline", "secondary": "online"})
        mgr = SessionManager(sessions_dir)
        with pytest.raises(RuntimeError, match="primary provider is offline"):
            await mgr.start(runtime_override="inprocess")
