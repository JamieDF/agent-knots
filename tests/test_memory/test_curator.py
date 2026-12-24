"""Stage 2: the five cases, conflicts settling, the curator's passes, the
task-approve summary, and the review routes."""

from __future__ import annotations

import json
import time

import pytest

from agent_knots.memory import conflicts, curator, service
from agent_knots.memory.service import Decision
from agent_knots.memory.store import SourceIn
from agent_knots.storage import memory_store


@pytest.fixture
def chat_model(monkeypatch):
    monkeypatch.setenv("AGENT_KNOTS_API_KEY", "sk-test")
    monkeypatch.setenv("AGENT_KNOTS_MODEL", "fake-chat")
    monkeypatch.setenv("AGENT_KNOTS_BASE_URL", "http://llm.test/v1")


def _src(session="s1", project=""):
    return SourceIn(who="curator", session_id=session, project_id=project, label=session)


def _judge(decision: Decision):
    return lambda cand, near: decision


def _save(st, hint, session="s1", **kw):
    kw.setdefault("saved_by", "curator")
    return service.save(st, hint=hint, source=_src(session, kw.pop("project", "")), **kw)


def _add_session(sid, events, *, task_id=None, project_id=None, state="ended", ts=None, name=None):
    from agent_knots.config import db_path
    from agent_knots.storage.db import get_connection

    ts = ts or time.time() - 3600
    c = get_connection(db_path())
    c.execute(
        "INSERT INTO sessions (id, task_id, project_id, state, started_at, updated_at, data) "
        "VALUES (?,?,?,?,?,?,?)",
        (sid, task_id, project_id, state, ts, ts, json.dumps({"name": name or sid})),
    )
    for i, (kind, text) in enumerate(events):
        c.execute("INSERT INTO session_events (session_id, ts, type, data) VALUES (?,?,?,?)",
                  (sid, ts + i, kind, json.dumps({"type": kind, "message": text, "timestamp": ts + i})))
    c.commit()


class TestFiveCases:
    def test_adds_detail_makes_a_version(self):
        st = memory_store()
        m = _save(st, "Commit as Jamie").memory
        out = _save(st, "Commit as Jamie using the noreply email", session="s2",
                    judge=_judge(Decision("adds_detail", m.id, merged={
                        "hint": "Commit as Jamie, with the noreply email", "summary": "", "points": []})))
        assert out.outcome == "updated" and out.memory.id == m.id
        assert out.memory.hint == "Commit as Jamie, with the noreply email"
        assert out.memory.evidence == 2
        assert [v.how for v in st.versions(m.id)][:2] == ["adds detail", "created"]

    def test_adds_detail_does_not_change_user_approved_memory(self):
        st = memory_store()
        approved = service.save(
            st, hint="Commit as Jamie", source=SourceIn(who="you"), saved_by="you",
        ).memory
        out = _save(st, "Commit as Jamie using the noreply email", session="s2",
                     judge=_judge(Decision("adds_detail", approved.id, merged={
                         "hint": "Commit as Jamie, with the noreply email", "summary": "", "points": []})))
        assert out.outcome == "skipped"
        assert "cannot change a memory approved by the user" in out.message()
        assert st.get(approved.id).hint == approved.hint and st.get(approved.id).approved

    def test_per_workspace_narrows_both(self):
        st = memory_store()
        m = _save(st, "Use uv for installs", project="ws-a").memory
        out = _save(st, "Use pip for installs", session="s2", project="ws-b",
                    judge=_judge(Decision("per_workspace", m.id)))
        assert out.outcome == "per_workspace"
        assert st.get(m.id).scope == "ws-a" and out.memory.scope == "ws-b"

    def test_exception_keeps_the_old_one(self):
        st = memory_store()
        m = _save(st, "Use uv for installs").memory
        out = _save(st, "Use pip for installs", session="s2",
                    judge=_judge(Decision("contradicts", m.id, "exception")))
        assert out.outcome == "exception" and out.memory.id == m.id
        assert st.counts()["total"] == 1

    def test_clear_change_replaces(self):
        st = memory_store()
        m = _save(st, "Use uv for installs").memory
        out = _save(st, "Use pip for installs", session="s2", change="clear", said_by_user=True,
                    judge=_judge(Decision("contradicts", m.id, "unclear")))
        assert out.outcome == "replaced"
        old = st.get(m.id)
        assert old.state == "superseded" and old.superseded_by == out.memory.id

    def test_unclear_settles_after_sessions_on_different_days(self, monkeypatch):
        st = memory_store()
        old = _save(st, "Use uv for installs").memory
        out = _save(st, "Use pip for installs", session="s2",
                    judge=_judge(Decision("contradicts", old.id, "unclear")))
        assert out.outcome == "conflict"
        assert st.get(old.id).state == "conflict" and st.get(out.memory.id).state == "conflict"
        assert st.get(old.id).confidence < old.confidence
        (c,) = st.conflicts()
        assert c.needed == 2

        # Same day twice only counts once.
        monkeypatch.setattr(conflicts, "day", lambda ts=None: "2026-12-05")
        _save(st, "Use pip for installs", session="s3")
        _save(st, "Use pip for installs", session="s4")
        assert st.conflicts()[0].days_seen() == 1
        monkeypatch.setattr(conflicts, "day", lambda ts=None: "2026-12-06")
        r = _save(st, "Use pip for installs", session="s5")
        assert r.settled and r.settled[-1]["outcome"] == "take_new"
        assert st.get(old.id).state == "superseded"
        assert st.get(out.memory.id).state == "active"
        assert not st.conflicts()

    def test_only_the_user_makes_a_clear_change(self):
        st = memory_store()
        m = _save(st, "Local dev uses SQLite").memory
        out = _save(st, "Local dev uses Postgres", session="s2",
                    judge=_judge(Decision("contradicts", m.id, "clear_change")))
        assert out.outcome == "conflict" and st.get(m.id).state == "conflict"

    def test_conflict_days_come_from_the_session(self):
        st = memory_store()
        old = _save(st, "Use uv for installs").memory
        _save(st, "Use pip for installs", session="s2",
              judge=_judge(Decision("contradicts", old.id, "unclear")))
        # Read in one pass today, said on two different days.
        _save(st, "Use pip for installs", session="s3", when=time.time() - 3 * 86400)
        r = _save(st, "Use pip for installs", session="s4", when=time.time() - 86400)
        assert r.settled and r.settled[-1]["outcome"] == "take_new"
        assert st.get(old.id).state == "superseded"

    def test_per_workspace_in_one_workspace_is_a_conflict(self):
        st = memory_store()
        m = _save(st, "Local dev uses SQLite", project="ws-a").memory
        out = _save(st, "Local dev uses Postgres", session="s2", project="ws-a",
                    judge=_judge(Decision("per_workspace", m.id)))
        assert out.outcome == "conflict" and st.get(m.id).state == "conflict"

    def test_clear_change_keeps_the_rest_of_the_memory(self):
        st = memory_store()
        m = _save(st, "shop-web: pnpm only; tests in tests/").memory
        out = _save(st, "Tests sit next to their components", session="s2", change="clear",
                    said_by_user=True, judge=_judge(Decision(
                        "contradicts", m.id, "clear_change", merged={
                            "hint": "shop-web: pnpm only; tests next to their components",
                            "summary": "", "points": []})))
        assert out.outcome == "replaced"
        assert out.memory.hint == "shop-web: pnpm only; tests next to their components"
        assert st.get(m.id).state == "superseded"

    def test_clear_change_ends_the_conflict_on_both_sides(self):
        st = memory_store()
        old = _save(st, "Tests go in tests/").memory
        mid = _save(st, "Tests sit next to components", session="s2",
                    judge=_judge(Decision("contradicts", old.id, "unclear"))).memory
        out = _save(st, "From now on tests sit beside components", session="s3", change="clear",
                    said_by_user=True, judge=_judge(Decision("contradicts", old.id, "unclear")))
        assert out.outcome == "replaced" and not st.conflicts("open")
        assert st.get(mid.id).state == "active"
        conflicts.apply_undo(st, out.undo)
        assert st.get(mid.id).state == "conflict" and len(st.conflicts("open")) == 1

    def test_old_way_seen_first_means_exception(self):
        st = memory_store()
        old = _save(st, "Use uv for installs").memory
        new = _save(st, "Use pip for installs", session="s2",
                    judge=_judge(Decision("contradicts", old.id, "unclear"))).memory
        _save(st, "Use uv for installs", session="s3")
        assert st.get(old.id).state == "active"
        faded = st.get(new.id)
        assert faded.state == "active" and faded.confidence <= conflicts.FADED
        assert "exception" in faded.reason

    def test_established_memories_need_more(self):
        assert conflicts.needed_for(1) == 2 and conflicts.needed_for(10) == 4

    def test_undo_puts_everything_back(self):
        st = memory_store()
        old = _save(st, "Use uv for installs").memory
        out = _save(st, "Use pip for installs", session="s2",
                    judge=_judge(Decision("contradicts", old.id, "unclear")))
        conflicts.apply_undo(st, out.undo)
        assert st.get(out.memory.id) is None
        assert st.get(old.id).state == "active" and st.get(old.id).confidence == old.confidence
        assert not st.conflicts()

    def test_judge_failure_saves_as_new(self):
        st = memory_store()
        _save(st, "Use uv for installs")

        def broken(cand, near):
            raise RuntimeError("model down")
        out = _save(st, "Use uv to install things", session="s2", judge=broken)
        assert out.outcome == "added"


class TestCurator:
    def test_scrub(self):
        text = "key sk-abcdefghijklmnopqrstuv and ghp_abcdefghijklmnopqrstuvwxyz1234 token=hunter2secret"
        out = curator.scrub(text)
        assert "sk-abc" not in out and "ghp_" not in out and "hunter2secret" not in out

    def test_render_skips_long_tool_output(self):
        assert curator.render_event({"type": "user", "message": "hi"}) == "USER: hi"
        long = {"type": "tool_result", "tool_result": {"stdout": "x" * 5000}}
        assert "left out" in curator.render_event(long)
        assert curator.render_event({"type": "thinking", "message": "hmm"}) == ""

    def test_streamed_reply_is_one_line(self):
        events = [(1, {"type": "message", "message": "Done"}), (2, {"type": "thinking", "message": "x"}),
                  (3, {"type": "message", "message": ". I used"}), (4, {"type": "message", "message": " uv."}),
                  (5, {"type": "tool_call", "tool_call": {"id": "c1", "name": "shell_tool", "args": {}}}),
                  (6, {"type": "tool_call", "tool_call": {"id": "c1", "name": "shell_tool", "args": {"a": 1}}}),
                  (7, {"type": "message", "message": ""}), (8, {"type": "message", "message": "Bye"})]
        assert curator.transcript_lines(events, "Use uv please") == [
            (1, "USER: Use uv please"), (1, "AGENT: Done. I used uv."),
            (6, 'AGENT ran shell_tool({"a": 1})'), (7, "AGENT: Bye")]

    def test_opening_prompt_is_read_once(self, chat_model, fake_chat):
        from agent_knots.config import db_path
        from agent_knots.storage.db import get_connection

        _add_session("so", [("message", "Sure"), ("message", ", done")])
        c = get_connection(db_path())
        c.execute("UPDATE sessions SET data = ? WHERE id = 'so'",
                  (json.dumps({"name": "so", "prompt": "Our staging server is birch"}),))
        c.commit()
        curator.run_pass(backfill=True)
        text = fake_chat.requests[-1]["messages"][1]["content"]
        assert "USER: Our staging server is birch" in text and "AGENT: Sure, done" in text
        assert "Date of this excerpt: " + time.strftime("%Y-%m-%d", time.localtime(time.time() - 3600)) in text

    def test_read_now_reads_once_and_undo(self, chat_model, fake_chat):
        _add_session("sa", [("user", "Always commit as Jamie please"), ("message", "Will do")])
        _add_session("sb", [("user", "Nothing to remember here"), ("message", "ok")],
                     ts=time.time() - 1800)
        fake_chat.extract = [{"memories": [{
            "hint": "Commit as Jamie", "summary": "Jamie wants commits authored as Jamie.",
            "kind": "preference", "scope": "everywhere", "quote": "Always commit as Jamie",
            "said_by_user": True}]}]
        assert curator.status()["unread"] == 2
        act = curator.run_pass(backfill=True)
        assert act and act["title"].startswith("Read 2 sessions")
        st = memory_store()
        (m,) = st.list()[0]
        assert m.hint == "Commit as Jamie" and m.kind == "preference" and not m.approved
        src = st.sources(m.id)[0]
        assert src.session_id == "sa" and src.quote == "Always commit as Jamie"
        assert src.who == "curator:user"
        assert curator.status()["unread"] == 0
        assert curator.run_pass(backfill=True) is None

        (row,) = st.activity()
        assert row["can_undo"] and row["items"][0]["outcome"] == "added"
        conflicts.apply_undo(st, st.activity_undo(row["id"]))
        assert st.get(m.id) is None

    def test_extractor_cannot_attribute_agent_claim_to_user(self, chat_model, fake_chat):
        st = memory_store()
        old = service.save(
            st, hint="Use uv for installs", source=SourceIn(who="you"), saved_by="you",
        ).memory
        _add_session("forged", [
            ("user", "What is the setup?"),
            ("message", "From now on use pip for installs."),
        ])
        fake_chat.extract = [{"memories": [{
            "hint": "Use pip for installs", "summary": "", "kind": "howto",
            "scope": "everywhere", "quote": "From now on use pip for installs",
            "said_by_user": True, "change": "clear"}]}]
        fake_chat.judge = [{"case": "contradicts", "target": old.id,
                            "contradiction": "clear_change"}]

        curator.run_pass(backfill=True)

        assert st.get(old.id).state == "conflict"
        new = next(memory for memory in st.list()[0] if memory.id != old.id)
        assert st.first_sources([new.id])[new.id].who == "curator"

    def test_scheduled_pass_never_reads_old_sessions(self, chat_model, fake_chat):
        from agent_knots.memory.settings import load
        _add_session("old", [("user", "from before"), ("message", "ok")], ts=time.time() - 30 * 86400)
        assert not curator.due(load())   # first look starts the clock
        _add_session("new", [("user", "fresh"), ("message", "ok")], ts=time.time() + 5)
        curator.run_pass(backfill=False)
        assert [u.session_id for u in curator.unread_sessions()] == ["old"]

    def test_read_now_reads_oldest_first(self, chat_model):
        _add_session("newer", [("user", "b"), ("message", "ok")], ts=time.time() - 3600)
        _add_session("older", [("user", "a"), ("message", "ok")], ts=time.time() - 7200)
        assert [u.session_id for u in curator.unread_sessions()] == ["older", "newer"]

    def test_live_sessions_wait_until_idle(self, chat_model):
        _add_session("busy", [("user", "hi"), ("message", "hello")], state="live", ts=time.time())
        assert curator.unread_sessions() == []
        assert len(curator.unread_sessions(idle_only=False)) == 1

    def test_no_model_no_pass(self, monkeypatch):
        for v in ("AGENT_KNOTS_API_KEY", "AGENT_KNOTS_MODEL", "AGENT_KNOTS_BASE_URL"):
            monkeypatch.delenv(v, raising=False)
        _add_session("sa", [("user", "hi"), ("message", "ok")])
        assert curator.run_pass(backfill=True) is None
        assert "No chat model" in curator.progress.error

    def test_task_summary(self, chat_model, fake_chat):
        from agent_knots.storage import task_store
        from agent_knots.task.models import Task

        task_store().create(Task(id="t-1", title="Add memory store", project="ws-a"))
        _add_session("st", [("user", "add the store"), ("message", "Added it under memory/")],
                     task_id="t-1", project_id="ws-a")
        fake_chat.summary = [{"hint": "The memory store lives in src/agent_knots/memory",
                              "summary": "Built in stage 1.", "points": ["store.py holds it"]}]
        out = curator.summarize_task("t-1")
        m = memory_store().get(out["memory_id"])
        assert m.kind == "lesson" and m.scope == "ws-a" and m.confidence == 0.6
        assert memory_store().activity()[0]["kind"] == "task_summary"


class TestReviewRoutes:
    @pytest.mark.asyncio
    async def test_conflicts_activity_merge_approve(self, client):
        st = memory_store()
        old = _save(st, "Use uv for installs").memory
        new = _save(st, "Use pip for installs", session="s2",
                    judge=_judge(Decision("contradicts", old.id, "unclear"))).memory

        r = await client.get("/api/memory/conflicts")
        (c,) = r.json()["conflicts"]
        assert c["old"]["id"] == old.id and c["new"]["id"] == new.id and c["conflict"]["needed"] == 2
        r = await client.post(f"/api/memory/conflicts/{c['conflict']['id']}/settle", json={"outcome": "take_new"})
        assert r.status_code == 200 and st.get(old.id).state == "superseded"

        act = (await client.get("/api/memory/activity")).json()["activity"]
        assert act[0]["kind"] == "you" and act[0]["can_undo"]
        assert (await client.post(f"/api/memory/activity/{act[0]['id']}/undo")).status_code == 200
        assert st.get(old.id).state == "conflict"
        assert (await client.post(f"/api/memory/activity/{act[0]['id']}/undo")).status_code == 404

        third = _save(st, "Prefer small pull requests", session="s3").memory
        r = await client.post(f"/api/memory/{third.id}/merge", json={"into": old.id})
        assert r.status_code == 200 and st.get(third.id).superseded_by == old.id
        assert st.get(old.id).evidence == 2

        r = await client.post("/api/memory/approve-all")
        assert r.json()["approved"] >= 1
        assert st.counts()["unapproved"] == 0

    @pytest.mark.asyncio
    async def test_curator_status_and_run(self, client):
        r = await client.get("/api/memory/curator")
        assert r.status_code == 200 and "unread" in r.json()
        r = await client.post("/api/memory/curator/test", json={"provider": ""})
        assert r.json()["ok"] is True


class TestThinkingModels:
    def _provider(self):
        from agent_knots.provider import ProviderConfig
        return ProviderConfig(model="m", api_key="k", base_url="http://x/v1")

    def test_reasoning_gets_room_on_top(self, monkeypatch):
        import httpx

        from agent_knots.memory import llm
        seen = {}

        def handler(request):
            seen.update(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
                "reasoning_content": "thinking...", "content": '{"ok": true}'}}]})
        monkeypatch.setattr(llm, "_transport", httpx.MockTransport(handler))
        assert llm.chat_json(self._provider(), "s", "u", max_tokens=20) == {"ok": True}
        assert seen["max_tokens"] == 20 + llm.REASONING_ALLOWANCE

    @pytest.mark.parametrize(
        "rejection_order",
        [("temperature", "response_format"), ("response_format", "temperature")],
    )
    def test_rejected_generation_options_are_removed_and_retried(self, monkeypatch, rejection_order):
        import httpx

        from agent_knots.memory import llm
        bodies = []

        def handler(request):
            body = json.loads(request.content)
            bodies.append(body)
            if len(bodies) < 3:
                option = rejection_order[len(bodies) - 1]
                assert option in body
                return httpx.Response(400, json={"error": {"message": f"{option} is not supported"}})
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": '{"ok": true}'}}]})

        monkeypatch.setattr(llm, "_transport", httpx.MockTransport(handler))
        assert llm.chat_json(self._provider(), "s", "u", max_tokens=20) == {"ok": True}
        assert len(bodies) == 3
        first, second = rejection_order
        assert first in bodies[0] and second in bodies[0]
        assert first not in bodies[1] and second in bodies[1]
        assert "temperature" not in bodies[2]
        assert "response_format" not in bodies[2]

    def test_out_of_tokens_while_thinking_says_so(self, monkeypatch):
        import httpx

        from agent_knots.memory import llm
        from agent_knots.memory.models import ModelError
        monkeypatch.setattr(llm, "_transport", httpx.MockTransport(lambda r: httpx.Response(200, json={
            "choices": [{"finish_reason": "length", "message": {"content": ""}}]})))
        with pytest.raises(ModelError, match="ran out of tokens"):
            llm.chat_json(self._provider(), "s", "u")
