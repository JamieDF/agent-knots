"""The prompt builder (prompts.py): layer order, empty layers, the repo's
AGENTS.md, overrides and custom instructions, and the HTTP API."""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from agent_knots import prompts
from agent_knots.project.models import Project
from agent_knots.prompts import (
    BUILTINS,
    REPO_INSTRUCTIONS_MAX_BYTES,
    PromptContext,
    PromptLayer,
    build_layers,
    build_prompt,
    load_config,
    read_repo_instructions,
    register_layer_provider,
    save_config,
    set_override,
    unregister_layer_provider,
)
from agent_knots.storage import project_store, reset_stores


def _keys(ctx: PromptContext) -> list[str]:
    return [layer.key for layer in build_layers(ctx)]


def _workspace(tmp_path: Path, **kw) -> Project:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    return project_store().create(Project(id="ws", name="WS", repository=str(repo), **kw))


class TestLayers:
    def test_order_with_every_layer(self, tmp_path):
        ws = _workspace(tmp_path, custom_instructions="Use tabs.")
        (Path(ws.repository) / "AGENTS.md").write_text("Run make test.")
        config = load_config()
        config.custom_instructions = "Be brief."
        save_config(config)

        ctx = PromptContext(
            mode="agent", project_id="ws", working_dir=ws.repository,
            session_prompt="You are the Builder.", workspace_context="## Workspace\nWS",
            task_context="## Current Task\nT", previous_context="## Previous Session Context",
            notes=["Unavailable credentials: gh"],
        )
        assert _keys(ctx) == [
            "role", "dev_server", "global", "workspace", "repo", "session",
            "workspace_context", "task", "previous", "notes",
        ]
        text = build_prompt(ctx)
        assert text.index("Be brief.") < text.index("Use tabs.") < text.index("Run make test.")
        assert text.index("Run make test.") < text.index("You are the Builder.")

    def test_empty_layers_are_skipped(self):
        assert _keys(PromptContext(mode="reviewer")) == ["role"]
        assert _keys(PromptContext(mode="agent", session_prompt="   ")) == ["role", "dev_server"]

    def test_lead_gets_lead_text_not_mode_text(self):
        layers = build_layers(PromptContext(role="lead", mode="agent", project_id="ws-x"))
        assert [layer.key for layer in layers] == ["role"]
        assert "lead agent for the workspace 'ws-x'" in layers[0].text
        assert "background=true" not in layers[0].text

    def test_global_lead_gets_its_extra_paragraph(self):
        assert "list_workspaces" in prompts.lead_text(None)
        assert "list_workspaces" not in prompts.lead_text("ws")

    def test_extra_layer_providers_plug_in_before_notes(self):
        def memories(ctx):
            return PromptLayer("memories", "Memories", "## Memories\n- uses SQLite", "memory")

        def broken(ctx):
            raise RuntimeError("down")

        register_layer_provider(memories)
        register_layer_provider(broken)
        try:
            assert _keys(PromptContext(mode="reviewer", notes=["n"])) == ["role", "memories", "notes"]
        finally:
            unregister_layer_provider(memories)
            unregister_layer_provider(broken)


class TestOverrides:
    def test_override_replaces_default_and_survives_a_restart(self):
        config = load_config()
        set_override(config, "reviewer", "Review like a hawk.")
        save_config(config)
        reset_stores()

        layers = build_layers(PromptContext(mode="reviewer"))
        assert layers[0].text == "Review like a hawk." and layers[0].source == "edited"

    def test_reset_and_default_text_drop_the_override(self):
        config = load_config()
        set_override(config, "agent", "x")
        set_override(config, "agent", None)
        set_override(config, "security", BUILTINS["security"].default)
        assert config.overrides == {}

    def test_lead_scope_placeholder_and_braces(self):
        config = load_config()
        set_override(config, "lead", "Lead of {scope}. Keep {braces} as typed.")
        save_config(config)
        assert prompts.lead_text("ws-a").startswith("Lead of the workspace 'ws-a'. Keep {braces}")

    def test_unknown_keys_in_the_blob_are_ignored(self):
        from agent_knots.storage.blobs import KEY_PROMPTS, set_blob

        set_blob(KEY_PROMPTS, {"overrides": {"nope": "x", "agent": 5}, "custom_instructions": 3})
        config = load_config()
        assert config.overrides == {} and config.custom_instructions == ""


class TestRepoInstructions:
    def test_agents_md_wins_over_claude_md(self, tmp_path):
        (tmp_path / "CLAUDE.md").write_text("claude")
        (tmp_path / "AGENTS.md").write_text("agents")
        found = read_repo_instructions(tmp_path)
        assert found is not None and found.filename == "AGENTS.md" and found.text == "agents"

    def test_claude_md_is_the_fallback(self, tmp_path):
        (tmp_path / "CLAUDE.md").write_text("claude")
        assert read_repo_instructions(tmp_path).filename == "CLAUDE.md"

    def test_missing_file_or_folder(self, tmp_path):
        assert read_repo_instructions(tmp_path) is None
        assert read_repo_instructions(tmp_path / "nope") is None
        assert read_repo_instructions(None) is None

    def test_capped_at_8kb(self, tmp_path):
        (tmp_path / "AGENTS.md").write_text("a" * (REPO_INSTRUCTIONS_MAX_BYTES + 500))
        found = read_repo_instructions(tmp_path)
        assert found.truncated and len(found.text) == REPO_INSTRUCTIONS_MAX_BYTES
        layer = next(x for x in build_layers(PromptContext(mode="agent", working_dir=str(tmp_path)))
                     if x.key == "repo")
        assert "cut off at 8 KB" in layer.text

    def test_workspace_can_turn_it_off(self, tmp_path):
        ws = _workspace(tmp_path, read_repo_instructions=False)
        (Path(ws.repository) / "AGENTS.md").write_text("Run make test.")
        assert "repo" not in _keys(PromptContext(project_id="ws", working_dir=ws.repository))


# ── sessions ─────────────────────────────────────────────────────────────


@pytest.fixture
def home(tmp_path, monkeypatch):
    from agent_knots.session.runtime import set_runtime_type

    monkeypatch.setenv("AGENT_KNOTS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_KNOTS_API_KEY", "sk-fake")
    monkeypatch.setenv("AGENT_KNOTS_MODEL", "fake/model")
    monkeypatch.setenv("AGENT_KNOTS_BASE_URL", "http://fake-does-not-exist.invalid")
    reset_stores()
    set_runtime_type("inprocess")
    yield tmp_path / "home"
    reset_stores()


@pytest.fixture
def repo_workspace(tmp_path, home):
    repo = tmp_path / "repo-a"
    repo.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.com"],
                 ["config", "user.name", "T"]):
        subprocess.run(["git", *args], cwd=repo, check=True)
    (repo / "AGENTS.md").write_text("Always run make check.")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "first"], cwd=repo, check=True)
    project_store().create(Project(id="ws-a", name="A", repository=str(repo)))
    return repo


@pytest.fixture
def mgr():
    from agent_knots.session.manager import SessionManager

    with tempfile.TemporaryDirectory() as d:
        yield SessionManager(Path(d))


async def _stop_all(m):
    for s in list(m.active):
        await m.stop(s.id)


class TestSessions:
    @pytest.mark.asyncio
    async def test_lead_prompt_has_layers_and_picks_up_edits_next_turn(self, repo_workspace, mgr):
        from agent_knots.session.lead import get_or_start_lead

        lead, _ = await get_or_start_lead(mgr, "ws-a")
        assert "Always run make check." in lead._agent.system_prompt
        assert "lead agent for the workspace 'ws-a'" in lead._agent.system_prompt

        config = load_config()
        config.custom_instructions = "Answer in French."
        set_override(config, "lead", "You lead {scope}, briefly.")
        save_config(config)
        ws = project_store().get("ws-a")
        ws.custom_instructions = "Ship small PRs."
        project_store().update(ws)

        async def no_model(session, agent, message):
            return None

        mgr._run_agent = no_model
        await mgr.send(lead.id, "hi")
        prompt = lead._agent.system_prompt
        assert prompt.startswith("You lead the workspace 'ws-a', briefly.")
        assert "Answer in French." in prompt and "Ship small PRs." in prompt
        assert [layer.key for layer in mgr.prompt_layers(lead.id)][:4] == ["role", "global", "workspace", "repo"]
        await _stop_all(mgr)

    @pytest.mark.asyncio
    async def test_agent_reads_agents_md_from_its_worktree(self, repo_workspace, mgr):
        session = await mgr.start(project_id="ws-a", mode="agent")
        assert session.working_dir != str(repo_workspace)  # its own worktree
        assert "Always run make check." in session._agent.system_prompt
        await _stop_all(mgr)


# ── API ──────────────────────────────────────────────────────────────────


@pytest.fixture
async def client(home, mgr):
    from agent_knots.cockpit.web.auth import load_or_create_token
    from agent_knots.cockpit.web.server import create_app
    from agent_knots.config import cockpit_token_file

    token = load_or_create_token(cockpit_token_file())
    app = create_app(mgr)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        c.cookies.set("agent-knots-session", token)
        yield c


class TestAPI:
    @pytest.mark.asyncio
    async def test_get_and_save(self, client):
        data = (await client.get("/api/prompts")).json()
        assert {b["key"] for b in data["builtins"]} == set(BUILTINS)
        assert not any(b["edited"] for b in data["builtins"])

        resp = await client.put("/api/prompts", json={
            "custom_instructions": "Be brief.", "overrides": {"reviewer": "Hawk."},
        })
        data = resp.json()
        assert data["custom_instructions"] == "Be brief."
        reviewer = next(b for b in data["builtins"] if b["key"] == "reviewer")
        assert reviewer["edited"] and reviewer["text"] == "Hawk."

        data = (await client.put("/api/prompts", json={"overrides": {"reviewer": None}})).json()
        reviewer = next(b for b in data["builtins"] if b["key"] == "reviewer")
        assert not reviewer["edited"] and reviewer["text"] == reviewer["default"]
        assert data["custom_instructions"] == "Be brief."

    @pytest.mark.asyncio
    async def test_unknown_override_is_refused(self, client):
        assert (await client.put("/api/prompts", json={"overrides": {"x": "y"}})).status_code == 400

    @pytest.mark.asyncio
    async def test_preview(self, client, repo_workspace):
        await client.put("/api/prompts", json={"custom_instructions": "Be brief."})
        layers = (await client.get("/api/prompts/preview", params={"kind": "lead", "workspace": "ws-a"})).json()["layers"]
        assert [x["key"] for x in layers] == ["role", "global", "repo", "workspace_context"]

        layers = (await client.get("/api/prompts/preview", params={"kind": "reviewer"})).json()["layers"]
        assert [x["key"] for x in layers] == ["role", "global", "task"]
        assert layers[-1]["source"] == "example"

        resp = await client.get("/api/prompts/preview", params={"kind": "lead", "workspace": "nope"})
        assert resp.status_code == 404
        assert (await client.get("/api/prompts/preview", params={"kind": "boss"})).status_code == 400

    @pytest.mark.asyncio
    async def test_preview_of_a_workflow_role(self, client):
        from agent_knots.workflows.store import WorkflowStore

        role = WorkflowStore().default().roles[0]
        layers = (await client.get("/api/prompts/preview", params={"kind": "agent", "workflow_role": role.key})).json()["layers"]
        session = next(x for x in layers if x["key"] == "session")
        assert session["text"] == role.prompt.strip() and session["label"] == "Role prompt"

    @pytest.mark.asyncio
    async def test_live_agent_prompt(self, client, repo_workspace, mgr):
        from agent_knots.session.lead import get_or_start_lead

        lead, _ = await get_or_start_lead(mgr, "ws-a")
        layers = (await client.get(f"/api/agent/{lead.id}/prompt")).json()["layers"]
        assert layers[0]["key"] == "role" and layers[0]["label"] == "Lead"
        assert (await client.get("/api/agent/nope/prompt")).status_code == 404
        await _stop_all(mgr)

    @pytest.mark.asyncio
    async def test_workspace_fields_round_trip(self, client):
        await client.post("/api/workspaces", json={
            "id": "w1", "name": "W1", "custom_instructions": "Hi", "read_repo_instructions": False,
        })
        ws = (await client.get("/api/workspaces/w1")).json()
        assert ws["custom_instructions"] == "Hi" and ws["read_repo_instructions"] is False
        await client.patch("/api/workspaces/w1", json={"read_repo_instructions": True, "custom_instructions": ""})
        ws = (await client.get("/api/workspaces/w1")).json()
        assert ws["custom_instructions"] == "" and ws["read_repo_instructions"] is True
