"""Hints in sessions, the memory tools, and the /api/memory routes."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from agent_knots.memory import hints, service
from agent_knots.memory import settings as msettings
from agent_knots.memory.store import SourceIn
from agent_knots.memory.tools import make_memory_tools
from agent_knots.prompts import PromptContext, build_layers
from agent_knots.storage import memory_store, reset_stores


def _seed():
    st = memory_store()
    for hint, kind in (("Running pytest needs uv sync --all-extras first", "howto"),
                       ("Jamie commits as Jamie with the noreply email", "preference"),
                       ("Playwright needs the chromium executablePath", "howto")):
        service.save(st, hint=hint, kind=kind, source=SourceIn(who="you"), saved_by="you")
    return st


class TestHints:
    def test_start_layer_and_no_repeats(self, with_embeddings):
        st = _seed()
        hits = hints.prepare_start("sess1", "fix the failing pytest run with uv", None)
        assert hits and hits[0].memory.hint.startswith("Running pytest")
        layers = build_layers(PromptContext(session_id="sess1"))
        mem = next(layer for layer in layers if layer.key == "memory")
        assert "## Related memories" in mem.text and f"[{hits[0].memory.id}]" in mem.text
        assert st.get(hits[0].memory.id).hinted == 1
        # The same memory isn't hinted again with a later message.
        again = hints.for_message("sess1", "pytest uv sync", None)
        assert hits[0].memory.id not in {h.memory.id for h in again}
        # No session, no layer (Settings preview).
        assert "memory" not in [layer.key for layer in build_layers(PromptContext())]
        hints.forget("sess1")
        assert "memory" not in [layer.key for layer in build_layers(PromptContext(session_id="sess1"))]

    def test_conflict_note_and_inline(self, with_embeddings):
        st = _seed()
        st.set_state("m-1", "conflict")
        s = msettings.load()
        s.hints.inline_strong, s.hints.inline_above = True, 0.0
        msettings.save(s)
        hits = hints.prepare_start("sess2", "running pytest needs uv sync all extras", None)
        text = hints.render(hits)
        assert "may have changed recently" in text
        assert "Check before relying on it.\n  Running pytest needs uv sync" in text
        hints.forget("sess2")

    def test_disabled_gives_nothing(self, with_embeddings):
        _seed()
        s = msettings.load()
        s.enabled = False
        msettings.save(s)
        assert hints.prepare_start("sess3", "pytest uv", None) == []


class TestTools:
    def test_search_recall_remember(self, with_embeddings):
        st = _seed()
        search_memory, recall_memory, remember = make_memory_tools(None, "sess4", "ws-a")
        out = search_memory(query="pytest uv sync")
        assert "[m-1]" in out and "recall_memory" in out
        text = recall_memory(memory_id="m-1")
        assert "Running pytest" in text and "seen in 1 session" in text
        assert st.get("m-1").opened == 1
        assert recall_memory(memory_id="m-99") == "No memory 'm-99'."

        saved = remember(hint="The cockpit token lives in ~/.agent-knots", kind="fact",
                         scope="workspace")
        assert saved.startswith("Saved as m-4")
        assert st.get("m-4").scope == "ws-a"
        assert st.sources("m-4")[0].who == "agent:agent"
        again = remember(hint="Running pytest needs uv sync --all-extras first", kind="howto")
        assert again.startswith("Already remembered as m-1")
        assert remember(hint="  ").startswith("A memory needs a hint")
        assert "No memory" in remember(hint="x", update_id="m-77")

    def test_superseded_recall_says_so(self):
        st = _seed()
        st.supersede("m-1", "m-2", "Switched.")
        _, recall_memory, _ = make_memory_tools(None, "sess5", None)
        assert "No longer true: replaced by m-2" in recall_memory(memory_id="m-1")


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
def mgr():
    from agent_knots.session.manager import SessionManager

    with tempfile.TemporaryDirectory() as d:
        yield SessionManager(Path(d))


class TestSessions:
    @pytest.mark.asyncio
    async def test_tools_hints_and_message_note(self, home, mgr, with_embeddings):
        _seed()
        session = await mgr.start(mode="assistant", system_prompt="Help with pytest and uv sync")
        names = {getattr(t, "tool_name", getattr(t, "__name__", "")) for t in session._agent.tool_registry.registry.values()} if hasattr(session._agent, "tool_registry") else set()
        assert {"search_memory", "recall_memory", "remember"} <= names
        assert "## Related memories" in session._agent.system_prompt

        sent: list[str] = []

        async def capture(s, agent, message):
            sent.append(message)

        mgr._run_agent = capture
        await mgr.send(session.id, "and Jamie commits with which email?")
        await session._task
        assert "[Related memories for this message." in sent[0]
        assert "Jamie commits as Jamie" in sent[0]
        events = [e for e in session._history if e.type == "memory"]
        assert events and events[-1].data["kind"] == "hints"
        # The transcript keeps your message as you wrote it.
        user = [e for e in session._history if e.type == "user"][-1]
        assert user.message == "and Jamie commits with which email?"
        await mgr.stop(session.id)
        assert "sess" not in hints._start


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
    async def test_settings_hide_keys(self, client, fake_models):
        r = await client.put("/api/memory/settings", json={
            "embeddings": {"api": "openai", "url": "http://m/v1/embeddings", "api_key": "sk-1",
                           "model": "bge"},
            "hints": {"limit": 3}, "approval": {"curator": "hold"},
        })
        d = r.json()
        assert d["embeddings"]["has_key"] and "api_key" not in d["embeddings"]
        assert d["hints"]["limit"] == 3 and d["hints"]["cutoff"] == 0.6
        assert d["approval"]["curator"] == "hold"
        # A null key keeps the stored one.
        await client.put("/api/memory/settings", json={
            "embeddings": {"api": "openai", "url": "http://m", "api_key": None, "model": "bge"}})
        assert msettings.load().embeddings.api_key == "sk-1"
        t = (await client.post("/api/memory/test", json={
            "job": "embeddings", "endpoint": {"api": "openai", "url": "http://m", "model": "bge"}})).json()
        assert t["ok"] and t["detail"] == "64 dimensions"

    @pytest.mark.asyncio
    async def test_crud_search_and_actions(self, client, with_embeddings):
        r = await client.post("/api/memory", json={"hint": "Run pytest via uv", "kind": "howto"})
        mid = r.json()["memory"]["id"]
        assert r.json()["memory"]["approved"]
        await client.post("/api/memory", json={"hint": "Commit as Jamie", "kind": "preference"})

        listing = (await client.get("/api/memory")).json()
        assert listing["total"] == 2
        found = (await client.get("/api/memory", params={"q": "pytest uv"})).json()
        assert found["mode"] == "hybrid" and found["hits"][0]["memory"]["id"] == mid
        assert "similarity" in found["hits"][0] and "cutoff" in found

        await client.put(f"/api/memory/{mid}", json={"hint": "Run pytest via uv run"})
        detail = (await client.get(f"/api/memory/{mid}")).json()
        assert detail["memory"]["hint"] == "Run pytest via uv run"
        assert [v["how"] for v in detail["versions"]] == ["edit", "created"]
        assert detail["sources"][0]["who"] == "you"
        old = detail["versions"][1]["id"]
        restored = (await client.post(f"/api/memory/{mid}/restore", json={"version_id": old})).json()
        assert restored["memory"]["hint"] == "Run pytest via uv"

        assert (await client.post(f"/api/memory/{mid}/pin", json={"pinned": True})).json()["memory"]["pinned"]
        assert (await client.post(f"/api/memory/{mid}/archive")).json()["memory"]["state"] == "archived"
        assert (await client.get("/api/memory")).json()["total"] == 1
        assert (await client.post(f"/api/memory/{mid}/unarchive")).json()["memory"]["state"] == "active"
        stats = (await client.get("/api/memory/stats")).json()
        assert stats["total"] == 2 and "last_30_days" in stats
        assert (await client.delete(f"/api/memory/{mid}")).status_code == 200
        assert (await client.get(f"/api/memory/{mid}")).status_code == 404
        assert (await client.post("/api/memory", json={"hint": " "})).status_code == 400

    @pytest.mark.asyncio
    async def test_reembed(self, client, with_embeddings):
        memory_store().create("needs a vector")
        assert (await client.post("/api/memory/reembed")).json() == {"embedded": 1}
