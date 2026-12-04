"""Stage 3: the nightly tidy, the weekly prompt review, the map, and
export/import."""

from __future__ import annotations

import time

import pytest

from agent_knots.memory import conflicts, upkeep
from agent_knots.memory.search import embedding_for
from agent_knots.memory.store import SourceIn
from agent_knots.storage import memory_store


@pytest.fixture
def chat_model(monkeypatch):
    monkeypatch.setenv("AGENT_KNOTS_API_KEY", "sk-test")
    monkeypatch.setenv("AGENT_KNOTS_MODEL", "fake-chat")
    monkeypatch.setenv("AGENT_KNOTS_BASE_URL", "http://llm.test/v1")


def _create(st, hint, **kw):
    vec, model = embedding_for(hint)
    return st.create(hint, source=SourceIn(who="curator", session_id=kw.pop("session", "s1")),
                     embedding=vec, embed_model=model, **kw)


class TestTidy:
    def test_archives_unused_and_undo(self):
        st = memory_store()
        never = _create(st, "Never opened memory")
        st._set(never.id, hinted=25)
        old = _create(st, "An old weak guess", confidence=0.3)
        st._set(old.id, created_at=time.time() - 120 * 86400)
        pinned = _create(st, "Pinned but never opened")
        st._set(pinned.id, hinted=30, pinned=1)
        keep = _create(st, "Useful and opened")
        st._set(keep.id, hinted=25, opened=10)

        act = upkeep.tidy()
        assert st.get(never.id).state == "archived" and st.get(old.id).state == "archived"
        assert st.get(pinned.id).state == "active" and st.get(keep.id).state == "active"
        assert "archived 2 unused" in act["detail"].lower()
        conflicts.apply_undo(st, st.activity_undo(act["id"]))
        assert st.get(never.id).state == "active"

    def test_narrows_scope_to_the_one_workspace_it_is_used_in(self):
        from agent_knots.config import db_path
        from agent_knots.storage.db import get_connection

        st = memory_store()
        m = _create(st, "Only matters in one repo")
        c = get_connection(db_path())
        for i in range(5):
            c.execute("INSERT INTO sessions (id, project_id, state, started_at, updated_at, data) "
                      "VALUES (?,?,?,?,?,?)", (f"w{i}", "ws-a", "ended", 0, 0, "{}"))
            st.record_use([m.id], f"w{i}", "opened")
        c.commit()
        upkeep.tidy()
        assert st.get(m.id).scope == "ws-a"

    def test_merges_near_duplicates(self, with_embeddings, chat_model, fake_chat):
        st = memory_store()
        a = _create(st, "Run pytest through uv run pytest", session="s1", approved=True)
        st._set(a.id, evidence=3)
        b = _create(st, "Run pytest through uv run pytest -q", session="s2")
        fake_chat.merge = [{"hint": "Run pytest with uv run pytest -q", "summary": "", "points": []}]
        act = upkeep.tidy()
        merged = st.get(a.id)
        assert merged.hint == "Run pytest with uv run pytest -q" and not merged.approved
        assert st.get(b.id).state == "superseded" and st.get(b.id).superseded_by == a.id
        assert "merged 2 near-duplicates into 1" in act["detail"].lower()
        conflicts.apply_undo(st, st.activity_undo(act["id"]))
        assert st.get(a.id).hint == "Run pytest through uv run pytest" and st.get(a.id).approved
        assert st.get(b.id).state == "active"

    def test_schedule(self):
        from datetime import datetime

        from agent_knots.memory.settings import load
        s = load()
        at3 = datetime(2026, 12, 5, 3, 10).timestamp()
        assert upkeep.tidy_due(s, at3) and not upkeep.tidy_due(s, at3 + 3 * 3600)
        upkeep.tidy(now=at3)
        assert not upkeep.tidy_due(s, at3 + 60)
        monday9 = datetime(2026, 12, 7, 9, 5).timestamp()
        assert upkeep.review_due(s, monday9) and not upkeep.review_due(s, monday9 + 86400)


class TestPromptReview:
    def _settled(self, st, hint="Commit as Jamie, never as the agent"):
        m = _create(st, hint, kind="preference", confidence=0.9)
        st._set(m.id, evidence=5)
        return m

    def test_suggest_and_accept(self, chat_model, fake_chat):
        from agent_knots import prompt_library, prompts
        st = memory_store()
        m = self._settled(st)
        fake_chat.review = [{"new_text": "Commit as Jamie, never as the agent.", "memory_ids": [m.id],
                             "reason": "Seen in 5 sessions."}]
        out = upkeep.review()
        (s,) = upkeep.suggestions()
        assert s["target"] == "custom_instructions" and s["after"].startswith("Commit as Jamie")
        assert out["suggestions"][0]["id"] == s["id"]
        upkeep.accept(s["id"])
        assert prompts.load_config().custom_instructions == "Commit as Jamie, never as the agent."
        assert prompt_library.versions("custom_instructions")[0].how == "suggested by memory review"
        assert st.get(m.id).state == "archived"
        assert not upkeep.suggestions()

    def test_dismissed_never_comes_back(self, chat_model, fake_chat):
        st = memory_store()
        m = self._settled(st)
        fake_chat.review = [{"new_text": "Commit as Jamie.", "memory_ids": [m.id], "reason": ""}]
        upkeep.review()
        upkeep.dismiss(upkeep.suggestions()[0]["id"])
        fake_chat.review = [{"new_text": "Commit as Jamie.", "memory_ids": [m.id], "reason": ""}]
        upkeep.review()
        assert not upkeep.suggestions()

    def test_changed_prompt_needs_an_edit(self, chat_model, fake_chat):
        from agent_knots import prompts
        st = memory_store()
        m = self._settled(st)
        fake_chat.review = [{"new_text": "Commit as Jamie.", "memory_ids": [m.id], "reason": ""}]
        upkeep.review()
        cfg = prompts.load_config()
        cfg.custom_instructions = "Something else"
        prompts.save_config(cfg)
        sid = upkeep.suggestions()[0]["id"]
        with pytest.raises(ValueError):
            upkeep.accept(sid)
        upkeep.accept(sid, "Something else\nCommit as Jamie.")
        assert prompts.load_config().custom_instructions == "Something else\nCommit as Jamie."

    def test_unsettled_memories_are_left_alone(self, chat_model, fake_chat):
        st = memory_store()
        _create(st, "Seen once", kind="preference", confidence=0.9)
        upkeep.review()
        assert not any("review a prompt" in r["messages"][0]["content"] for r in fake_chat.requests)


class TestMapAndExport:
    def test_map(self, with_embeddings):
        st = memory_store()
        for h in ("pytest needs uv", "commit as Jamie", "playwright needs chromium", "small PRs"):
            _create(st, h)
        out = upkeep.memory_map()
        assert len(out["points"]) == 4
        assert all(0 <= p["x"] <= 1 and 0 <= p["y"] <= 1 for p in out["points"])

    def test_export_import_round_trip(self):
        st = memory_store()
        a = _create(st, "Commit as Jamie", kind="preference", approved=True)
        b = _create(st, "Commit with the bot")
        st.supersede(b.id, a.id, "replaced")
        data = upkeep.export()
        assert {m["hint"] for m in data["memories"]} == {"Commit as Jamie", "Commit with the bot"}
        st.delete(a.id)
        st.delete(b.id)
        assert upkeep.import_(data) == {"added": 2, "skipped": 0}
        items, _ = st.list(states=None)
        by_hint = {m.hint: m for m in items}
        assert by_hint["Commit as Jamie"].approved and by_hint["Commit as Jamie"].kind == "preference"
        assert by_hint["Commit with the bot"].superseded_by == by_hint["Commit as Jamie"].id
        assert upkeep.import_(data)["skipped"] == 2
        with pytest.raises(ValueError):
            upkeep.import_({"nope": 1})
