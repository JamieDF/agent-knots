"""Hints in sessions, the memory tools, and the /api/memory routes."""

from __future__ import annotations

import pytest

from agent_knots.memory import hints, service
from agent_knots.memory import settings as msettings
from agent_knots.memory.store import SourceIn
from agent_knots.memory.tools import make_memory_tools
from agent_knots.prompts import PromptContext, build_layers
from agent_knots.storage import memory_store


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
        search_memory, recall_memory, remember, *_ = make_memory_tools(None, "sess4", "ws-a")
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
        _, recall_memory, *_ = make_memory_tools(None, "sess5", None)
        assert "No longer true: replaced by m-2" in recall_memory(memory_id="m-1")


class TestWrongFacts:
    """An agent's wrong note mustn't get "confirmed" by the sessions it was
    hinted to, and agents must see where a memory came from."""

    def _agent_note(self, st):
        return service.save(
            st, hint="ADR 0002 in the repo is stale", kind="fact", saved_by="remember",
            source=SourceIn(who="agent:lead", session_id="s-orig", project_id="ws-a",
                            label="Tidy docs"),
        ).memory

    def test_echo_after_hint_adds_no_evidence(self, with_embeddings):
        st = memory_store()
        m = self._agent_note(st)
        hits = hints.prepare_start("s-later", "is ADR 0002 stale in the repo", "ws-a")
        assert m.id in {h.memory.id for h in hits}
        before = st.get(m.id)
        saved = service.save(
            st, hint="ADR 0002 in the repo is stale", kind="fact", saved_by="curator",
            source=SourceIn(who="curator", session_id="s-later", project_id="ws-a"))
        after = st.get(m.id)
        assert saved.outcome == "repeat" and saved.echo
        assert "doesn't back it up" in saved.message()
        assert (after.evidence, after.confidence) == (before.evidence, before.confidence)
        assert [s.kind for s in st.sources(m.id)] == ["first", "echo"]
        # A session that was never shown it still counts.
        fresh = service.save(
            st, hint="ADR 0002 in the repo is stale", kind="fact", saved_by="curator",
            source=SourceIn(who="curator", session_id="s-other", project_id="ws-a"))
        assert not fresh.echo and st.get(m.id).evidence == before.evidence + 1
        # Undo takes the echo back out of the audit trail too.
        from agent_knots.memory import conflicts
        conflicts.apply_undo(st, saved.undo)
        assert "echo" not in [s.kind for s in st.sources(m.id)]
        hints.forget("s-later")

    def test_worker_repeating_its_leads_hint_is_an_echo(self, with_embeddings):
        """A lead's hint reaches a worker through its brief: the worker
        saying it again isn't fresh evidence either."""
        st = memory_store()
        m = self._agent_note(st)
        st._conn.execute(
            "INSERT INTO sessions (id, parent_id, state, started_at, updated_at, data) "
            "VALUES ('w-1', 'lead-1', 'running', 0, 0, '{}')")
        st._conn.commit()
        st.record_use([m.id], "lead-1", "hinted")
        saved = service.save(
            st, hint="ADR 0002 in the repo is stale", kind="fact", saved_by="remember",
            source=SourceIn(who="agent:w", session_id="w-1", project_id="ws-a"))
        assert saved.echo and st.get(m.id).evidence == 1

    def test_search_then_remember_is_an_echo(self, with_embeddings):
        st = memory_store()
        m = self._agent_note(st)
        search_memory, _, remember, *_ = make_memory_tools(None, "s-search", "ws-a")
        assert f"[{m.id}]" in search_memory(query="ADR 0002 stale")
        out = remember(hint="ADR 0002 in the repo is stale", kind="fact")
        assert "doesn't back it up" in out
        assert st.get(m.id).evidence == 1
        # Searching isn't counted as a hint shown.
        assert st.get(m.id).hinted == 0

    def test_hints_and_recall_show_the_source(self, with_embeddings):
        st = memory_store()
        m = self._agent_note(st)
        _seed()
        hits = hints.prepare_start("s-src", "ADR 0002 stale; pytest uv sync", "ws-a")
        text = hints.render(hits)
        assert "dispute_memory" in text and "not checked facts" in text
        line = next(x for x in text.splitlines() if f"[{m.id}]" in x)
        assert "agent note from 20" in line and "unchecked" in line
        user_line = next(x for x in text.splitlines() if "Running pytest" in x)
        assert "checked by the user" in user_line
        _, recall_memory, *_ = make_memory_tools(None, "s-src", "ws-a")
        rec = recall_memory(memory_id=m.id)
        assert "first saved by agent lead in \"Tidy docs\"" in rec
        assert "Not checked by the user" in rec
        hints.forget("s-src")

    def test_recall_counts_commits_since(self, with_embeddings, tmp_path):
        import subprocess

        from agent_knots.memory.tools import source_text

        st = memory_store()
        m = self._agent_note(st)
        st._conn.execute("UPDATE memory_sources SET ts = ts - 86400 WHERE memory_id = ?", (m.id,))
        st._conn.commit()
        for args in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@x", "commit",
                                      "-q", "--allow-empty", "-m", "later"]):
            subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)
        assert "1 commit landed in this repo since" in source_text(st.get(m.id), str(tmp_path))
        assert "landed" not in source_text(st.get(m.id), None)

    def test_dispute_holds_an_agent_note(self, with_embeddings):
        st = memory_store()
        m = self._agent_note(st)
        *_, dispute = make_memory_tools(None, "s-check", "ws-a")
        assert dispute.tool_name == "dispute_memory"
        out = dispute(memory_id=m.id, why="docs/adr/0002.md on main is current")
        assert "out of use" in out
        held = st.get(m.id)
        assert held.state == "held" and "docs/adr/0002.md" in held.reason
        assert held.confidence < m.confidence
        act = st.activity(1)[0]
        assert act["kind"] == "dispute" and act["can_undo"]
        # Held memories aren't hinted any more.
        later = hints.prepare_start("s-n", "ADR 0002 stale", "ws-a")
        assert m.id not in {h.memory.id for h in later}
        from agent_knots.memory import conflicts
        conflicts.apply_undo(st, st.activity_undo(act["id"]))
        assert st.get(m.id).state == "active"
        assert dispute(memory_id="m-404", why="x") == "No memory 'm-404'."
        assert "Say what you checked" in dispute(memory_id=m.id, why="  ")
        hints.forget("s-n")

    def test_what_the_user_said_isnt_called_an_agent_note(self, with_embeddings):
        """The curator picking up the user's own words: agents are told it's
        the user's, a dispute only flags it, and the user saying it again in
        a session that was hinted it still counts."""
        st = memory_store()
        m = service.save(
            st, hint="Jamie wants small PRs", kind="preference", saved_by="curator",
            said_by_user=True,
            source=SourceIn(who="curator:user", session_id="s-u1", project_id="ws-a")).memory
        hits = hints.prepare_start("s-u2", "Jamie wants small PRs", "ws-a")
        line = next(x for x in hints.render(hits).splitlines() if f"[{m.id}]" in x)
        assert "the user said so on 20" in line and "agent note" not in line
        again = service.save(
            st, hint="Jamie wants small PRs", kind="preference", saved_by="curator",
            said_by_user=True,
            source=SourceIn(who="curator:user", session_id="s-u2", project_id="ws-a"))
        assert not again.echo and st.get(m.id).evidence == 2
        outcome, _ = service.dispute(st, m.id, "the user asked for one big PR", who="agent:x")
        assert outcome == "flagged" and st.get(m.id).state == "active"
        hints.forget("s-u2")

    def test_searched_rows_stay_out_of_activity(self, with_embeddings):
        st = _seed()
        st.record_use(["m-1"], "s-q", "searched")
        assert st.uses("m-1") == []
        assert st.get("m-1").hinted == 0

    def test_dispute_keeps_the_users_own(self, with_embeddings):
        st = _seed()
        *_, dispute = make_memory_tools(None, "s-check2", None)
        out = dispute(memory_id="m-1", why="pytest runs fine without uv sync now")
        assert "came from the user" in out
        assert st.get("m-1").state == "active"
        assert "your memory m-1" in st.activity(1)[0]["title"]


# ── sessions ─────────────────────────────────────────────────────────────


class TestSessions:
    @pytest.mark.asyncio
    async def test_tools_hints_and_message_note(self, home, mgr, with_embeddings):
        _seed()
        session = await mgr.start(mode="assistant", system_prompt="Help with pytest and uv sync")
        names = {getattr(t, "tool_name", getattr(t, "__name__", "")) for t in session._agent.tool_registry.registry.values()} if hasattr(session._agent, "tool_registry") else set()
        assert {"search_memory", "recall_memory", "remember", "memory_about"} <= names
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


class TestAPI:
    @pytest.mark.asyncio
    async def test_settings_hide_keys(self, client, fake_models):
        r = await client.put("/api/memory/settings", json={
            "embeddings": {"api": "openai", "url": "https://m/v1/embeddings", "api_key": "sk-1",
                           "model": "bge"},
            "hints": {"limit": 3}, "approval": {"curator": "hold"},
        })
        d = r.json()
        assert d["embeddings"]["has_key"] and "api_key" not in d["embeddings"]
        assert d["hints"]["limit"] == 3 and d["hints"]["cutoff"] == 0.6
        assert d["approval"]["curator"] == "hold"
        # A null key keeps the stored one.
        await client.put("/api/memory/settings", json={
            "embeddings": {"api": "openai", "url": "https://m", "api_key": None, "model": "bge"}})
        assert msettings.load().embeddings.api_key == "sk-1"
        t = (await client.post("/api/memory/test", json={
            "job": "embeddings", "endpoint": {"api": "openai", "url": "https://m", "model": "bge"}})).json()
        assert t["ok"] and t["detail"] == "64 dimensions"

    @pytest.mark.asyncio
    async def test_saved_key_is_not_reused_for_a_different_origin(
        self, client, monkeypatch,
    ):
        from agent_knots.memory import models

        seen = []
        monkeypatch.setattr(models, "_addresses", lambda host, port: ["8.8.8.8"])

        def probe(job, endpoint):
            seen.append(endpoint)
            return models.ProbeResult(True, 1, "ok")

        monkeypatch.setattr(models, "probe", probe)
        await client.put("/api/memory/settings", json={
            "embeddings": {"api": "openai", "url": "https://old.example/v1",
                           "api_key": "stored-secret", "model": "bge"},
        })
        r = await client.post("/api/memory/test", json={
            "job": "embeddings",
            "endpoint": {"api": "openai", "url": "https://new.example", "model": "bge"},
        })
        assert r.status_code == 200 and seen[-1].api_key == ""
        assert msettings.load().embeddings.api_key == "stored-secret"

        await client.put("/api/memory/settings", json={
            "embeddings": {"api": "openai", "url": "https://new.example", "model": "bge"},
        })
        assert msettings.load().embeddings.api_key == ""

    @pytest.mark.asyncio
    async def test_private_endpoint_requires_opt_in_on_save_and_test(self, client, fake_models):
        endpoint = {"api": "tei", "url": "http://127.0.0.1:8090", "model": "local"}
        r = await client.put("/api/memory/settings", json={"embeddings": endpoint})
        assert r.status_code == 400

        trusted = {**endpoint, "allow_private": True}
        r = await client.put("/api/memory/settings", json={"embeddings": trusted})
        assert r.status_code == 200 and r.json()["embeddings"]["allow_private"]
        r = await client.post("/api/memory/test", json={"job": "embeddings", "endpoint": trusted})
        assert r.status_code == 200 and r.json()["ok"]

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
