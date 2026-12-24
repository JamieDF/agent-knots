"""Tests for subagents (session/subagents.py) and ask_user forwarding.

Tool functions are called via asyncio.to_thread because that's how
Strands runs synchronous tools: a worker thread with no event loop of its
own. The old delegate_task shipped broken precisely because its tests
called it directly on the loop instead.
"""

import asyncio
import subprocess
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_knots.events import Event, EventType
from agent_knots.session.manager import Session, SessionManager
from agent_knots.session.subagents import (
    MAX_LIVE_CHILDREN,
    build_result,
    final_text,
    format_result,
    make_subagent_tools,
)


@pytest.fixture
def sessions_dir():
    with tempfile.TemporaryDirectory() as d:
        yield Path(d)


@pytest.fixture
def home(tmp_path, monkeypatch):
    from agent_knots.session.runtime import set_runtime_type
    from agent_knots.storage import reset_stores

    monkeypatch.setenv("AGENT_KNOTS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_KNOTS_API_KEY", "sk-fake")
    monkeypatch.setenv("AGENT_KNOTS_MODEL", "fake/model")
    monkeypatch.setenv("AGENT_KNOTS_BASE_URL", "http://fake-does-not-exist.invalid")
    reset_stores()
    set_runtime_type("inprocess")
    yield tmp_path / "home"
    reset_stores()


@pytest.fixture
def git_workspace(tmp_path, home):
    from agent_knots.project.models import Project
    from agent_knots.storage import project_store

    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.com"],
                 ["config", "user.name", "T"]):
        subprocess.run(["git", *args], cwd=repo, check=True)
    (repo / "README.md").write_text("hello\n")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True)
    project_store().create(Project(id="ws", name="WS", repository=str(repo)))
    return repo


def _tools(mgr, parent_id):
    return {
        (getattr(t, "tool_name", None) or t.__name__): getattr(t, "_tool_func", t)
        for t in make_subagent_tools(mgr, parent_id)
    }


async def _parent(mgr, **kw):
    return await mgr.start(
        model="fake/model", api_key="fake-key", base_url="http://fake",
        runtime_override="inprocess", **kw,
    )


async def _stop_all(mgr):
    for s in list(mgr.active):
        await mgr.stop(s.id)


class TestSpawn:
    @pytest.mark.asyncio
    async def test_spawn_starts_a_child_off_thread_with_a_parent_link(self, home, sessions_dir):
        mgr = SessionManager(sessions_dir)
        parent = await _parent(mgr)
        spawn = _tools(mgr, parent.id)["spawn_agent"]

        info = await asyncio.to_thread(spawn, title="Write tests", instructions="Add tests for x")

        child = mgr.get(info["agent_id"])
        assert child is not None
        assert child.parent_id == parent.id
        assert child.task_id == info["task_id"]
        assert info["status"] == "started"
        await _stop_all(mgr)

    @pytest.mark.asyncio
    async def test_spawn_forwards_the_tool_invocation_context(
        self, home, sessions_dir, monkeypatch,
    ):
        mgr = SessionManager(sessions_dir)
        parent = await _parent(mgr)
        child = Session(id="child", parent_id=parent.id)
        context = object()
        seen = []

        async def fake_start(**kwargs):
            seen.append(kwargs.get("invocation_context"))
            mgr._sessions[child.id] = child
            return child

        monkeypatch.setattr(mgr, "start", fake_start)
        tools = make_subagent_tools(mgr, parent.id)
        spawn_tool = next(t for t in tools if t.tool_name == "spawn_agent")
        spawn = spawn_tool._tool_func

        info = await asyncio.to_thread(
            spawn, title="Write tests", instructions="Add tests for x",
            tool_context=SimpleNamespace(invocation_context=context),
        )

        assert info["agent_id"] == child.id
        assert seen == [context]
        schema = spawn_tool.tool_spec["inputSchema"]["json"]["properties"]
        assert "tool_context" not in schema
        await _stop_all(mgr)

    @pytest.mark.asyncio
    async def test_message_forwards_the_tool_invocation_context(
        self, home, sessions_dir, monkeypatch,
    ):
        mgr = SessionManager(sessions_dir)
        parent = await _parent(mgr)
        child = Session(id="child", parent_id=parent.id)
        mgr._sessions[child.id] = child
        context = object()
        seen = []

        async def fake_deliver(session_id, message, *, source, invocation_context=None):
            seen.append((session_id, message, source, invocation_context))
            return "sent"

        monkeypatch.setattr(mgr, "deliver", fake_deliver)
        message = _tools(mgr, parent.id)["message_agent"]

        result = await asyncio.to_thread(
            message, "child", "keep going",
            tool_context=SimpleNamespace(invocation_context=context),
        )

        assert result == {"status": "sent"}
        assert seen == [("child", "keep going", "parent", context)]
        await _stop_all(mgr)

    @pytest.mark.asyncio
    async def test_child_works_in_the_parents_workspace_on_its_own_worktree(
        self, home, sessions_dir, git_workspace,
    ):
        """The old delegate_task bug: the child got no workspace and ran in
        an empty folder. Now it gets the parent's repo, on its own branch."""
        from agent_knots.gitutil import current_branch, is_linked_worktree
        from agent_knots.storage import task_store

        mgr = SessionManager(sessions_dir)
        parent = await _parent(mgr, project_id="ws")
        spawn = _tools(mgr, parent.id)["spawn_agent"]

        info = await asyncio.to_thread(spawn, title="Fix the readme", instructions="Fix it")

        child = mgr.get(info["agent_id"])
        assert child.project_id == "ws"
        assert child.branch == "knots/fix-the-readme" == info["branch"]
        assert is_linked_worktree(Path(child.working_dir))
        assert child.working_dir != parent.working_dir
        assert current_branch(git_workspace) == "main"
        task = task_store().get(info["task_id"])
        assert task.project == "ws"
        assert task.created_by == f"agent:{parent.name}"
        await _stop_all(mgr)

    @pytest.mark.asyncio
    async def test_without_a_workspace_the_child_shares_the_parents_folder(
        self, home, sessions_dir,
    ):
        mgr = SessionManager(sessions_dir)
        parent = await _parent(mgr)
        info = await asyncio.to_thread(
            _tools(mgr, parent.id)["spawn_agent"], title="t", instructions="i",
        )
        assert mgr.get(info["agent_id"]).working_dir == parent.working_dir
        await _stop_all(mgr)

    @pytest.mark.asyncio
    async def test_parent_sees_a_delegate_event(self, home, sessions_dir):
        mgr = SessionManager(sessions_dir)
        parent = await _parent(mgr)
        spawn = _tools(mgr, parent.id)["spawn_agent"]
        await asyncio.to_thread(spawn, title="Sub", instructions="i")
        delegates = [e for e in parent._history if e.type == EventType.DELEGATE]
        assert delegates and delegates[-1].data["title"] == "Sub"
        assert delegates[-1].data["sub_session_id"]
        await _stop_all(mgr)

    @pytest.mark.asyncio
    async def test_only_top_level_sessions_can_spawn(self, home, sessions_dir):
        mgr = SessionManager(sessions_dir)
        parent = await _parent(mgr)
        assert "spawn_agent" in parent._agent.tool_names
        info = await asyncio.to_thread(
            _tools(mgr, parent.id)["spawn_agent"], title="t", instructions="i",
        )
        child = mgr.get(info["agent_id"])
        assert "spawn_agent" not in child._agent.tool_names
        assert "ask_user" in child._agent.tool_names
        await _stop_all(mgr)

    @pytest.mark.asyncio
    async def test_live_children_are_capped(self, home, sessions_dir):
        mgr = SessionManager(sessions_dir)
        parent = await _parent(mgr)
        spawn = _tools(mgr, parent.id)["spawn_agent"]
        for i in range(MAX_LIVE_CHILDREN):
            assert "agent_id" in await asyncio.to_thread(spawn, title=f"t{i}", instructions="i")
        over = await asyncio.to_thread(spawn, title="one too many", instructions="i")
        assert "error" in over
        await _stop_all(mgr)


class TestSupervision:
    @pytest.mark.asyncio
    async def test_list_and_check_only_see_own_children(self, home, sessions_dir):
        mgr = SessionManager(sessions_dir)
        parent = await _parent(mgr)
        other = await _parent(mgr)
        mine = await asyncio.to_thread(
            _tools(mgr, parent.id)["spawn_agent"], title="Mine", instructions="i",
        )
        theirs = await asyncio.to_thread(
            _tools(mgr, other.id)["spawn_agent"], title="Theirs", instructions="i",
        )
        tools = _tools(mgr, parent.id)

        listed = await asyncio.to_thread(tools["list_agents"])
        assert [a["agent_id"] for a in listed["agents"]] == [mine["agent_id"]]
        assert listed["agents"][0]["title"] == "Mine"
        assert "error" in await asyncio.to_thread(tools["check_agent"], agent_id=theirs["agent_id"])
        checked = await asyncio.to_thread(tools["check_agent"], agent_id=mine["agent_id"])
        assert checked["name"] == mgr.get(mine["agent_id"]).name
        await _stop_all(mgr)

    @pytest.mark.asyncio
    async def test_stopped_children_still_listed_as_ended(self, home, sessions_dir):
        mgr = SessionManager(sessions_dir)
        parent = await _parent(mgr)
        tools = _tools(mgr, parent.id)
        info = await asyncio.to_thread(tools["spawn_agent"], title="t", instructions="i")

        stopped = await asyncio.to_thread(tools["stop_agent"], agent_id=info["agent_id"])

        assert stopped["status"] == "stopped"
        assert mgr.get(info["agent_id"]) is None
        listed = await asyncio.to_thread(tools["list_agents"])
        states = [(a["agent_id"], a["state"]) for a in listed["agents"]]
        assert states == [(info["agent_id"], "ended")]
        await _stop_all(mgr)

    @pytest.mark.asyncio
    async def test_message_agent_answers_a_pending_question(self, home, sessions_dir):
        mgr = SessionManager(sessions_dir)
        parent = await _parent(mgr)
        tools = _tools(mgr, parent.id)
        info = await asyncio.to_thread(tools["spawn_agent"], title="t", instructions="i")
        child = mgr.get(info["agent_id"])
        child._pending_question = {"event": threading.Event(), "answer": None,
                                   "question": "SQLite or JSONL?", "options": None}

        out = await asyncio.to_thread(
            tools["message_agent"], agent_id=child.id, message="SQLite",
        )

        assert out == {"status": "answered its question"}
        assert child._pending_question["answer"] == "SQLite"
        assert child._pending_question["event"].is_set()
        await _stop_all(mgr)


class TestReportingBack:
    @pytest.mark.asyncio
    async def test_finished_child_turn_is_posted_to_an_idle_parent(
        self, home, sessions_dir, monkeypatch,
    ):
        mgr = SessionManager(sessions_dir)
        parent = await _parent(mgr)
        info = await asyncio.to_thread(
            _tools(mgr, parent.id)["spawn_agent"], title="Count files", instructions="i",
        )
        child = mgr.get(info["agent_id"])
        for msg in ("Agent started.",):
            child._broadcast(Event(type=EventType.STATE_CHANGE, session_id=child.id, message=msg))
        for part in ("There are ", "12 files."):
            child._broadcast(Event(type=EventType.MESSAGE, session_id=child.id, message=part))

        sent: list[tuple[str, str, str]] = []

        async def fake_send(session_id, message, *, source="user", reserved=False):
            sent.append((session_id, message, source))

        monkeypatch.setattr(mgr, "send", fake_send)
        mgr._after_turn(child)
        for _ in range(50):
            if sent:
                break
            await asyncio.sleep(0.02)

        assert sent and sent[0][0] == parent.id and sent[0][2] == "subagent"
        text = sent[0][1]
        assert text.startswith(f"[subagent result] {child.name}")
        assert '"Count files"' in text
        assert "There are 12 files." in text
        results = [e for e in parent._history
                   if e.type == EventType.DELEGATE and (e.data or {}).get("kind") == "result"]
        assert results and results[-1].data["sub_session_id"] == child.id
        await _stop_all(mgr)

    @pytest.mark.asyncio
    async def test_message_to_a_busy_session_waits_for_its_turn_to_end(
        self, home, sessions_dir, monkeypatch,
    ):
        mgr = SessionManager(sessions_dir)
        session = await _parent(mgr)
        blocker = asyncio.get_running_loop().create_future()
        session._task = asyncio.ensure_future(blocker)

        assert await mgr.deliver(session.id, "result one", source="subagent") == "queued"
        assert await mgr.deliver(session.id, "result two", source="subagent") == "queued"

        sent = []

        async def fake_send(session_id, message, *, source="user", reserved=False):
            sent.append((message, source))

        monkeypatch.setattr(mgr, "send", fake_send)
        blocker.set_result(None)
        await asyncio.sleep(0)
        mgr._after_turn(session)
        await asyncio.sleep(0.05)

        assert sent == [("result one\n\nresult two", "subagent")]
        assert session._inbox == []
        await _stop_all(mgr)

    @pytest.mark.asyncio
    async def test_child_question_is_forwarded_to_the_parent(self, home, sessions_dir, monkeypatch):
        from agent_knots.session.features import make_ask_user_tool

        mgr = SessionManager(sessions_dir)
        parent = await _parent(mgr)
        info = await asyncio.to_thread(
            _tools(mgr, parent.id)["spawn_agent"], title="t", instructions="i",
        )
        child = mgr.get(info["agent_id"])
        delivered = []

        async def fake_deliver(session_id, message, *, source):
            delivered.append((session_id, message))
            return "sent"

        monkeypatch.setattr(mgr, "deliver", fake_deliver)
        ask = make_ask_user_tool(mgr, child.id)
        ask_fn = getattr(ask, "_tool_func", ask)
        asking = asyncio.ensure_future(
            asyncio.to_thread(ask_fn, question="Which DB?", options=["A", "B"]),
        )
        for _ in range(100):
            if delivered and child._pending_question:
                break
            await asyncio.sleep(0.02)

        assert delivered and delivered[0][0] == parent.id
        assert "Which DB?" in delivered[0][1] and child.id in delivered[0][1]
        child._pending_question["answer"] = "A"
        child._pending_question["event"].set()
        assert (await asyncio.wait_for(asking, 2))["answer"] == "A"
        await _stop_all(mgr)

    @pytest.mark.asyncio
    async def test_cancellation_releases_a_pending_question(self, sessions_dir):
        from agent_knots.session.features import make_ask_user_tool

        mgr = SessionManager(sessions_dir)
        session = Session()
        mgr._sessions[session.id] = session
        ask = make_ask_user_tool(mgr, session.id)
        ask_fn = getattr(ask, "_tool_func", ask)
        asking = asyncio.ensure_future(asyncio.to_thread(ask_fn, question="Continue?"))

        for _ in range(100):
            if session._pending_question:
                break
            await asyncio.sleep(0.02)
        assert session._pending_question is not None

        try:
            await session.cancel(end_session=False)
            result = await asyncio.wait_for(asking, 2)
        finally:
            pending = session._pending_question
            if pending is not None:
                pending["event"].set()

        assert "cancelled" in result["error"].lower()
        assert session._pending_question is None

    @pytest.mark.asyncio
    async def test_cancelling_a_plan_is_not_a_request_for_changes(self, sessions_dir):
        from agent_knots.session.features import make_propose_plan_tool

        mgr = SessionManager(sessions_dir)
        session = Session()
        mgr._sessions[session.id] = session
        propose = make_propose_plan_tool(mgr, session.id)
        propose_fn = getattr(propose, "_tool_func", propose)
        proposing = asyncio.ensure_future(
            asyncio.to_thread(propose_fn, summary="Plan", tasks=[{"title": "A"}]),
        )
        for _ in range(100):
            if session._pending_question:
                break
            await asyncio.sleep(0.02)
        assert session._pending_question is not None

        await session.cancel(end_session=False)

        assert await asyncio.wait_for(proposing, 2) == {"error": "Cancelled"}
        assert session._pending_question is None


class TestResultHelpers:
    def test_final_text_is_the_latest_turn_only(self):
        s = Session(id="s1", name="quiet-heron")
        for t, m in [(EventType.STATE_CHANGE, "Agent started."), (EventType.MESSAGE, "old"),
                     (EventType.STATE_CHANGE, "Agent finished."),
                     (EventType.STATE_CHANGE, "Agent started."), (EventType.MESSAGE, "new "),
                     (EventType.MESSAGE, "reply")]:
            s._history.append(Event(type=t, session_id="s1", message=m))
        assert final_text(s) == "new reply"

    def test_format_result_includes_progress_and_truncates(self):
        text = format_result({
            "agent_id": "a1", "name": "quiet-heron", "state": "idle", "title": "Schema",
            "task_status": "review", "criteria_met": 2, "criteria_total": 3,
            "files_changed": ["a.py", "b.py"], "lines_added": 10, "lines_deleted": 2,
            "branch": "knots/schema", "final_message": "x" * 5000,
        })
        assert "criteria: 2/3 met" in text
        assert "files: 2 changed (+10 −2)" in text
        assert "branch: knots/schema" in text
        assert "truncated" in text and len(text) < 3000

    def test_build_result_reads_the_worktree(self, home, git_workspace):
        s = Session(id="s1", name="n", working_dir=str(git_workspace))
        (git_workspace / "new.txt").write_text("a\nb\n")
        r = build_result(s)
        assert r["files_changed"] == ["new.txt"]
        assert r["lines_added"] == 2


    def test_build_result_falls_back_to_the_progress_log(self, home):
        """Real-model finding: moving a task to review pauses the agent
        before it writes a reply, so the parent got "(no reply text)"."""
        from agent_knots.storage import task_store
        from agent_knots.task.models import ProgressEntry, Task

        task = Task(id="T-1", title="Add HELLO.md")
        task.log_progress(ProgressEntry(entry="Created HELLO.md", actions_taken=["committed d07864e"]))
        task_store().create(task)
        r = build_result(Session(id="s1", name="n", task_id="T-1"))
        assert "Created HELLO.md" in r["final_message"]
        assert "committed d07864e" in r["final_message"]

    def test_build_result_prefers_the_agents_own_reply(self, home):
        from agent_knots.storage import task_store
        from agent_knots.task.models import ProgressEntry, Task

        task = Task(id="T-1", title="t")
        task.log_progress(ProgressEntry(entry="progress note"))
        task_store().create(task)
        s = Session(id="s1", name="n", task_id="T-1")
        s._history += [Event(type=EventType.STATE_CHANGE, session_id="s1", message="Agent started."),
                       Event(type=EventType.MESSAGE, session_id="s1", message="All done.")]
        assert build_result(s)["final_message"] == "All done."


class TestSendNeverCancelsABusyTurn:
    """Real-model finding: send() waited for a running turn with
    wait_for(timeout=30), which cancels on timeout, so a message to an
    agent busy for >30s killed its work."""

    @pytest.mark.asyncio
    async def test_send_to_a_busy_agent_lets_its_turn_finish(self, home, sessions_dir, monkeypatch):
        mgr = SessionManager(sessions_dir)
        session = await _parent(mgr)
        finished, started = [], []

        async def fake_run(sess, agent, message):
            started.append(message)
            await asyncio.sleep(0.3)  # a "slow" turn
            finished.append(message)

        monkeypatch.setattr(mgr, "_run_agent", fake_run)
        # Compress time: any timeout on waiting is far shorter than the turn.
        real_wait_for = asyncio.wait_for
        monkeypatch.setattr(asyncio, "wait_for", lambda aw, timeout=None: real_wait_for(aw, 0.05))

        await mgr.send(session.id, "long job")
        await mgr.send(session.id, "follow-up")
        await asyncio.wait([session._task])

        assert started == ["long job", "follow-up"]
        assert finished == ["long job", "follow-up"]
        await _stop_all(mgr)


class TestNoOverlappingTurns:
    """Audit fix: two messages reaching an idle session at the same moment
    used to both start a turn (send() yields before creating the task)."""

    @pytest.mark.asyncio
    async def test_simultaneous_deliveries_start_one_turn_and_queue_the_other(
        self, home, sessions_dir, monkeypatch,
    ):
        mgr = SessionManager(sessions_dir)
        session = await _parent(mgr)
        turns = []

        async def fake_run(sess, agent, message):
            turns.append(message)
            await asyncio.sleep(0.05)

        monkeypatch.setattr(mgr, "_run_agent", fake_run)
        results = await asyncio.gather(
            mgr.deliver(session.id, "report A", source="subagent"),
            mgr.deliver(session.id, "report B", source="subagent"),
        )

        assert sorted(results) == ["queued", "sent"]
        await asyncio.sleep(0.01)
        assert turns == ["report A"] or turns == ["report B"]
        assert [m for m, _ in session._inbox] in (["report A"], ["report B"])
        await _stop_all(mgr)

    @pytest.mark.asyncio
    async def test_a_message_during_the_inbox_flush_queues(self, home, sessions_dir, monkeypatch):
        mgr = SessionManager(sessions_dir)
        session = await _parent(mgr)
        turns = []

        async def fake_run(sess, agent, message):
            turns.append(message)
            await asyncio.sleep(0.05)

        monkeypatch.setattr(mgr, "_run_agent", fake_run)
        session._inbox.append(("queued earlier", "user"))
        mgr._after_turn(session)  # schedules the flush, doesn't run it yet

        status = await mgr.deliver(session.id, "arrived during flush", source="subagent")

        assert status == "queued"
        await asyncio.sleep(0.01)
        assert turns == ["queued earlier"]
        await _stop_all(mgr)

    @pytest.mark.asyncio
    async def test_inbox_flushes_one_sender_at_a_time(self, home, sessions_dir, monkeypatch):
        mgr = SessionManager(sessions_dir)
        session = await _parent(mgr)
        sent = []

        async def fake_send(session_id, message, *, source="user", reserved=False):
            sent.append((message, source))
            if reserved:
                session._starting -= 1

        monkeypatch.setattr(mgr, "send", fake_send)
        session._inbox[:] = [("u1", "user"), ("u2", "user"), ("r1", "subagent")]

        mgr._after_turn(session)
        await asyncio.sleep(0.01)
        assert sent == [("u1\n\nu2", "user")]
        assert session._inbox == [("r1", "subagent")]

        mgr._after_turn(session)
        await asyncio.sleep(0.01)
        assert sent[-1] == ("r1", "subagent")
        await _stop_all(mgr)


class TestSpawnTimeouts:
    """Audit fix: timeouts used to leave work running unseen."""

    @pytest.mark.asyncio
    async def test_a_slow_start_is_reported_as_starting_not_failed(
        self, home, sessions_dir, monkeypatch,
    ):
        from agent_knots.session import subagents

        mgr = SessionManager(sessions_dir)
        parent = await _parent(mgr)
        spawn = _tools(mgr, parent.id)["spawn_agent"]
        monkeypatch.setattr(subagents, "_START_TIMEOUT", 0.2)
        real_start = mgr.start

        async def slow_start(**kw):
            await asyncio.sleep(0.6)
            return await real_start(**kw)

        monkeypatch.setattr(mgr, "start", slow_start)
        # _START_TIMEOUT is read when the tools are made.
        spawn = _tools(mgr, parent.id)["spawn_agent"]

        info = await asyncio.to_thread(spawn, title="Slow", instructions="i")

        assert info["status"] == "starting" and "error" not in info
        for _ in range(50):
            if any(s.parent_id == parent.id for s in mgr.active):
                break
            await asyncio.sleep(0.05)
        assert any(s.parent_id == parent.id for s in mgr.active), "the start carried on"
        await _stop_all(mgr)

    @pytest.mark.asyncio
    async def test_a_timed_out_wait_stops_waiting(self, home, sessions_dir, monkeypatch):
        from agent_knots.session import subagents

        cancelled = asyncio.Event()

        async def never_finishes(child):
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        monkeypatch.setattr(subagents, "_wait_for_turn", never_finishes)
        mgr = SessionManager(sessions_dir)
        parent = await _parent(mgr)
        spawn = _tools(mgr, parent.id)["spawn_agent"]

        info = await asyncio.to_thread(
            spawn, title="Long", instructions="i", wait=True, wait_minutes=0.005,
        )

        assert info["status"] == "still running"
        await asyncio.wait_for(cancelled.wait(), 2)
        assert mgr.get(info["agent_id"])._report_to_parent is True
        await _stop_all(mgr)
