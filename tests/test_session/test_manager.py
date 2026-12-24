"""Tests for SessionManager and Session."""

import asyncio
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_knots.events import Event, EventType
from agent_knots.session.manager import Session, SessionManager


@pytest.fixture
def sessions_dir():
    with tempfile.TemporaryDirectory() as d:
        yield Path(d)


@pytest.fixture
def agent_knots_home(tmp_path, monkeypatch):
    """Isolate AGENT_KNOTS_HOME so tests never touch the real user config,
    and reset the global runtime-type setting between tests."""
    monkeypatch.setenv("AGENT_KNOTS_HOME", str(tmp_path))
    from agent_knots.session.runtime import set_runtime_type
    from agent_knots.storage import reset_stores
    reset_stores()
    set_runtime_type("inprocess")
    yield tmp_path
    reset_stores()


class TestSession:
    def test_default_id_is_generated(self):
        s = Session()
        assert len(s.id) == 12
        assert s.id.isalnum()

    def test_id_can_be_set(self):
        s = Session(id="abc123")
        assert s.id == "abc123"

    def test_defaults(self):
        s = Session()
        assert s.mode == "agent"
        assert s.task_id is None
        assert s.project_id is None
        assert s.tokens_used == 0
        assert s.cost_usd == 0.0

    def test_running_when_no_task(self):
        s = Session()
        assert not s.running

    @pytest.mark.asyncio
    async def test_cancel_no_task(self):
        s = Session()
        await s.cancel()  # should not raise

    @pytest.mark.asyncio
    @pytest.mark.parametrize("end_session", [False, True])
    async def test_cancel_sets_the_signal_and_calls_the_sync_sdk(self, end_session):
        class FakeAgent:
            def __init__(self):
                self.calls = []

            def cancel(self, **kwargs):
                self.calls.append(kwargs)

        agent = FakeAgent()
        session = Session(_agent=agent)

        await session.cancel(end_session=end_session)

        assert session._cancel_signal.is_set()
        assert agent.calls == [{"cancel_background_tasks": end_session}]

    @pytest.mark.asyncio
    async def test_cancel_allows_cooperative_cleanup_to_finish(self):
        session = Session()
        cleaned = False

        async def run():
            nonlocal cleaned
            while not session._cancel_signal.is_set():
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.02)
            cleaned = True

        session._task = asyncio.create_task(run())

        await session.cancel(end_session=False)

        assert cleaned
        assert not session._task.cancelled()

    @pytest.mark.asyncio
    async def test_cancel_forces_an_uncooperative_task_after_the_grace_period(
        self, monkeypatch,
    ):
        from agent_knots.session import manager as manager_module

        monkeypatch.setattr(manager_module, "CANCEL_GRACE_SECONDS", 0.01)
        session = Session()
        session._task = asyncio.create_task(asyncio.sleep(30))

        await session.cancel()

        assert session._task.cancelled()

    @pytest.mark.asyncio
    async def test_broadcast_delivers_to_subscriber(self):
        s = Session()
        q = s.subscribe()
        s._broadcast(Event(type=EventType.MESSAGE, session_id=s.id, message="hi"))
        evt = await q.get()
        assert evt.message == "hi"

    @pytest.mark.asyncio
    async def test_broadcast_fans_out_to_multiple_subscribers(self):
        """Regression test: a second SSE viewer used to race the first
        for events on one shared queue and silently lose them."""
        s = Session()
        q1 = s.subscribe()
        q2 = s.subscribe()
        s._broadcast(Event(type=EventType.MESSAGE, session_id=s.id, message="hi"))
        assert (await q1.get()).message == "hi"
        assert (await q2.get()).message == "hi"

    @pytest.mark.asyncio
    async def test_subscribe_replays_history(self):
        """A subscriber connecting after events already happened (e.g. a
        second browser tab opened mid-session) should still see them."""
        s = Session()
        s._broadcast(Event(type=EventType.MESSAGE, session_id=s.id, message="before"))
        q = s.subscribe()
        evt = await q.get()
        assert evt.message == "before"

    @pytest.mark.asyncio
    async def test_unsubscribe_stops_delivery(self):
        s = Session()
        q = s.subscribe()
        s.unsubscribe(q)
        s._broadcast(Event(type=EventType.MESSAGE, session_id=s.id, message="hi"))
        assert q.empty()

    def test_history_bounded(self):
        s = Session()
        s._history_limit = 3
        for i in range(5):
            s._broadcast(Event(type=EventType.MESSAGE, session_id=s.id, message=str(i)))
        assert len(s._history) == 3
        assert [e.message for e in s._history] == ["2", "3", "4"]


class TestChunkToEvent:
    def test_event_chunk_skipped(self):
        """contentBlockDelta events are skipped (we use data+delta instead)."""
        evt = SessionManager._chunk_to_event("sid", {
            "event": {"contentBlockDelta": {"delta": {"text": "hello"}}},
        })
        assert evt is None

    def test_data_delta_is_emitted_as_is(self):
        """Strands sends each text fragment once, as an increment. A
        fragment equal to (or starting with) the one before is new text:
        this used to drop it, turning "PINEAPPLE-77" into "PINEAPPLE-7"."""
        state: dict = {}
        out = []
        for frag in ["PINEAPPLE-", "7", "7", " and ", "and", " the", " the", "re"]:
            evt = SessionManager._chunk_to_event("sid", {"data": frag, "delta": {"text": frag}}, state)
            out.append(evt.message)
        assert "".join(out) == "PINEAPPLE-77 and and the there"

    def test_think_tag_split_across_fragments(self):
        state: dict = {}
        evts = []
        for frag in ["<thi", "nk>pondering</th", "ink>", "Answer < 4"]:
            e = SessionManager._chunk_to_event("sid", {"data": frag, "delta": {"text": frag}}, state)
            evts += e if isinstance(e, list) else [e] if e else []
        thinking = "".join(e.message for e in evts if e.type == EventType.THINKING)
        reply = "".join(e.message for e in evts if e.type == EventType.MESSAGE)
        assert thinking == "pondering"
        assert reply == "Answer < 4"

    def test_message_chunk(self):
        """Real Strands chunk: final message."""
        evt = SessionManager._chunk_to_event("sid", {
            "message": {"role": "assistant", "content": [{"text": "final response"}]},
        })
        assert evt is not None
        assert evt.type == EventType.MESSAGE
        assert "final response" in evt.message

    def test_thinking_split_across_multiple_deltas(self):
        """Regression: found via a real MiniMax M2.7 call. <think>...</think>
        commonly arrives split across several data+delta chunks, where only
        the FIRST fragment literally starts with "<think>". The old
        per-fragment _is_thinking() heuristic had no memory of a think
        block already being open, so every later fragment (including the
        one carrying the closing tag) was misclassified as MESSAGE — most
        of the model's actual reasoning leaked into the visible reply, tag
        literals included."""
        state: dict = {}
        evt1 = SessionManager._chunk_to_event("sid", {
            "data": "<think>\nThe user", "delta": {"text": "<think>\nThe user"},
        }, state)
        assert evt1.type == EventType.THINKING
        assert "<think>" not in evt1.message
        assert evt1.message == "\nThe user"

        # Second fragment carries the closing tag partway through, AND
        # some (whitespace) message text right after it in the very same
        # delta — this must split into two events, not get lumped into
        # one THINKING blob (that used to leak real response text into
        # the thinking bubble) or one MESSAGE blob (which would show the
        # tail of the model's reasoning as if it were the actual reply).
        full = " wants to know X.\n</think>\n\n"
        evt2 = SessionManager._chunk_to_event("sid", {
            "data": full, "delta": {"text": full},
        }, state)
        assert isinstance(evt2, list) and len(evt2) == 2
        assert evt2[0].type == EventType.THINKING
        assert "</think>" not in evt2[0].message
        assert "wants to know X" in evt2[0].message
        assert evt2[1].type == EventType.MESSAGE

        # A subsequent fragment with no tags at all is back to MESSAGE.
        full2 = "The answer is 4."
        evt3 = SessionManager._chunk_to_event("sid", {
            "data": full2, "delta": {"text": full2},
        }, state)
        assert evt3.type == EventType.MESSAGE
        assert evt3.message == "The answer is 4."

    def test_think_close_and_response_in_same_delta(self):
        """Regression: a real MiniMax response where the </think> close tag
        and the start of the actual reply arrived in the exact same delta
        fragment (not split across chunks like the test above) — e.g.
        "...to help</think>\\n\\nHello! I'm here...". The old code
        classified the WHOLE fragment as one type based only on the state
        from before this delta, so the real reply text after the tag got
        rendered inside the collapsed "thinking" bubble instead of as the
        actual message."""
        state = {"in_think": True}
        evt = SessionManager._chunk_to_event("sid", {
            "data": "...to help</think>\n\nHello! I'm here.",
            "delta": {"text": "...to help</think>\n\nHello! I'm here."},
        }, state)
        assert isinstance(evt, list) and len(evt) == 2
        assert evt[0].type == EventType.THINKING
        assert evt[0].message == "...to help"
        assert evt[1].type == EventType.MESSAGE
        assert evt[1].message == "\n\nHello! I'm here."
        assert state["in_think"] is False

    def test_final_message_chunk_suppressed_after_streaming(self):
        """Once a turn's text was already streamed via data+delta chunks,
        Strands' final 'message' chunk re-sends the whole thing again —
        emitting another event for it doubled every response in the UI."""
        state: dict = {}
        SessionManager._chunk_to_event("sid", {
            "data": "Hello!", "delta": {"text": "Hello!"},
        }, state)
        assert state["streamed_any"] is True

        evt = SessionManager._chunk_to_event("sid", {
            "message": {"role": "assistant", "content": [{"text": "Hello!"}]},
        }, state)
        assert evt is None

    def test_final_message_chunk_kept_when_nothing_streamed(self):
        """A provider that never sends data+delta chunks (no streaming)
        still needs its one final message chunk to actually show up."""
        state: dict = {}
        evt = SessionManager._chunk_to_event("sid", {
            "message": {"role": "assistant", "content": [{"text": "Hello!"}]},
        }, state)
        assert evt is not None
        assert evt.type == EventType.MESSAGE
        assert evt.message == "Hello!"

    def test_message_with_think(self):
        """MiniMax returns <think> tags in content."""
        evt = SessionManager._chunk_to_event("sid", {
            "message": {"role": "assistant", "content": [
                {"text": "<think>\nreasoning here\n</think>\n\nactual answer"}
            ]},
        })
        assert evt is not None
        assert evt.type == EventType.MESSAGE
        assert "actual answer" in evt.message
        assert "reasoning" not in evt.message  # thinking stripped

    def test_streamed_tool_call_emits_only_when_args_change(self):
        """Real-model finding: one TOOL_CALL per streamed argument fragment
        (778 events for 7 calls), nearly all repeating the same args."""
        state: dict = {}
        start = SessionManager._chunk_to_event("sid", {"event": {"contentBlockStart": {
            "start": {"toolUse": {"toolUseId": "t1", "name": "shell_tool"}}}}}, state)
        assert start.type == EventType.TOOL_CALL
        events = []
        raw = '{"command": "ls -la"}'
        for i in range(1, len(raw) + 1):
            evt = SessionManager._chunk_to_event("sid", {"type": "tool_use_stream", "current_tool_use": {
                "toolUseId": "t1", "name": "shell_tool", "input": raw[:i]}}, state)
            if evt is not None:
                events.append(evt)
        assert len(events) == 1
        assert events[0].tool_call.args == {"command": "ls -la"}

    def test_tool_result_success_populates_tool_result(self):
        """Regression: Event.tool_result used to be left unset entirely
        for every TOOL_RESULT event, so the frontend had no reliable way
        to tell a failed tool call from a successful one and rendered
        both identically. Strands' own status field ("success"/"error")
        is tool-agnostic — works for the shell tool's exit code as much
        as the editor/calculator/task tools, none of which have one."""
        evt = SessionManager._chunk_to_event("sid", {
            "message": {"role": "user", "content": [{"toolResult": {
                "toolUseId": "tool-1",
                "status": "success",
                "content": [{"text": "done"}],
            }}]},
        })
        assert evt is not None
        assert evt.type == EventType.TOOL_RESULT
        assert evt.tool_result is not None
        assert evt.tool_result.tool_call_id == "tool-1"
        assert evt.tool_result.exit_code == 0
        assert evt.tool_result.error == ""
        assert evt.tool_result.stdout == "done"

    def test_tool_result_error_populates_tool_result(self):
        evt = SessionManager._chunk_to_event("sid", {
            "message": {"role": "user", "content": [{"toolResult": {
                "toolUseId": "tool-2",
                "status": "error",
                "content": [{"text": "command not found"}],
            }}]},
        })
        assert evt is not None
        assert evt.tool_result is not None
        assert evt.tool_result.exit_code == 1
        assert evt.tool_result.error == "command not found"
        assert evt.tool_result.stdout == ""

    def test_result_chunk_skipped(self):
        """Real Strands chunk: result. _run_agent already broadcasts its
        own "Agent finished." once the stream loop ends — this chunk
        always precedes that, so it must produce no event of its own or
        the message doubles up ("Agent finished. Agent finished.")."""
        evt = SessionManager._chunk_to_event("sid", {
            "result": "AgentResult(...)",
        })
        assert evt is None

    def test_lifecycle_skipped(self):
        """Lifecycle bookmarks should be skipped."""
        assert SessionManager._chunk_to_event("sid", {"init_event_loop": True}) is None
        assert SessionManager._chunk_to_event("sid", {"start": True}) is None

    def test_none_chunk(self):
        assert SessionManager._chunk_to_event("sid", None) is None

    def test_string_chunk(self):
        """Strings are not valid chunks."""
        assert SessionManager._chunk_to_event("sid", "hello") is None

    def test_empty_dict(self):
        """Empty dicts produce no event."""
        assert SessionManager._chunk_to_event("sid", {}) is None


class TestSessionManager:
    def test_initial_state(self, sessions_dir):
        mgr = SessionManager(sessions_dir)
        assert mgr.active == []
        assert mgr.get("nonexistent") is None

    @pytest.mark.asyncio
    async def test_stop_nonexistent(self, sessions_dir):
        mgr = SessionManager(sessions_dir)
        await mgr.stop("nonexistent")  # should not raise

    @pytest.mark.asyncio
    async def test_stop_kills_tracked_background_processes(self, sessions_dir):
        """Regression guard: background=true shell commands (dev servers)
        are tracked on the session precisely so stop() can clean them up
        — otherwise they'd outlive the session they were started from
        forever."""
        import os

        from agent_knots.sandbox_tools import run_background

        s = Session()
        result = run_background("sleep 30", cwd=None)
        s._background_pids.append(result["pid"])

        mgr = SessionManager(sessions_dir)
        mgr._sessions[s.id] = s

        def is_alive(pid: int) -> bool:
            try:
                os.kill(pid, 0)
                return True
            except ProcessLookupError:
                return False

        assert is_alive(result["pid"])
        await mgr.stop(s.id)
        assert not is_alive(result["pid"])

    @pytest.mark.asyncio
    async def test_send_nonexistent(self, sessions_dir):
        mgr = SessionManager(sessions_dir)
        with pytest.raises(ValueError, match="not found"):
            await mgr.send("nonexistent", "hello")

    @pytest.mark.asyncio
    async def test_set_mode_nonexistent(self, sessions_dir):
        mgr = SessionManager(sessions_dir)
        with pytest.raises(ValueError, match="not found"):
            await mgr.set_mode("nonexistent", "assistant")

    @pytest.mark.asyncio
    async def test_set_autonomous_nonexistent(self, sessions_dir):
        mgr = SessionManager(sessions_dir)
        with pytest.raises(ValueError, match="not found"):
            await mgr.set_autonomous("nonexistent", True)

    @pytest.mark.asyncio
    async def test_set_autonomous_off_interrupts_a_running_turn(self, sessions_dir):
        """Turning autonomous off is the 'hold up' action — it must stop
        whatever's currently running immediately, not just flip a label."""
        mgr = SessionManager(sessions_dir)
        s = Session(mode="agent")

        class ForeverAgent:
            async def stream_async(self, prompt, **kwargs):
                while True:
                    await asyncio.sleep(10)
                    yield {}

        s._agent = ForeverAgent()
        mgr._sessions[s.id] = s
        s._task = asyncio.create_task(mgr._run_agent(s, s._agent, "go"))
        await asyncio.sleep(0.05)
        assert s.running

        await mgr.set_autonomous(s.id, False)

        assert not s.running
        assert s.mode == "assistant"
        assert s.id in mgr._sessions  # session survives, unlike stop()

    @pytest.mark.asyncio
    async def test_set_autonomous_off_when_idle_is_a_clean_noop_besides_the_mode_flip(self, sessions_dir):
        mgr = SessionManager(sessions_dir)
        s = Session(mode="agent")
        mgr._sessions[s.id] = s

        await mgr.set_autonomous(s.id, False)

        assert s.mode == "assistant"

    @pytest.mark.asyncio
    async def test_set_autonomous_on_without_a_task_does_not_send_a_resume_message(self, sessions_dir):
        mgr = SessionManager(sessions_dir)
        s = Session(mode="assistant", task_id=None)
        mgr._sessions[s.id] = s

        await mgr.set_autonomous(s.id, True)

        assert s.mode == "agent"
        assert s._task is None  # no send() was triggered

    @pytest.mark.asyncio
    async def test_set_autonomous_on_with_a_task_sends_a_resume_message(self, sessions_dir):
        mgr = SessionManager(sessions_dir)
        s = Session(mode="assistant", task_id="T-1")

        class QuickAgent:
            async def stream_async(self, prompt, **kwargs):
                return
                yield {}  # pragma: no cover — makes this an async generator

        s._agent = QuickAgent()
        mgr._sessions[s.id] = s

        await mgr.set_autonomous(s.id, True)
        await asyncio.sleep(0.05)

        assert s.mode == "agent"
        assert any(
            e.type == EventType.USER and "Resume working on the task" in e.message
            for e in s._history
        )

    def test_checkpoint_nonexistent(self, sessions_dir):
        mgr = SessionManager(sessions_dir)
        with pytest.raises(ValueError, match="not found"):
            mgr.checkpoint("nonexistent", "before refactor")

    def test_revert_nonexistent(self, sessions_dir):
        mgr = SessionManager(sessions_dir)
        with pytest.raises(ValueError, match="not found"):
            mgr.revert("nonexistent", "before refactor")

    def test_checkpoint_broadcasts_event(self, sessions_dir):
        mgr = SessionManager(sessions_dir)
        s = Session()
        mgr._sessions[s.id] = s
        q = s.subscribe()
        mgr.checkpoint(s.id, "before refactor")
        evt = q.get_nowait()
        assert evt.type == EventType.CHECKPOINT
        assert evt.message == "before refactor"

    def test_revert_broadcasts_state_change_not_a_real_revert(self, sessions_dir):
        """revert() is explicitly a no-op — it only logs the action."""
        mgr = SessionManager(sessions_dir)
        s = Session()
        mgr._sessions[s.id] = s
        q = s.subscribe()
        mgr.revert(s.id, "before refactor")
        evt = q.get_nowait()
        assert evt.type == EventType.STATE_CHANGE
        assert "not implemented" in evt.message

    @pytest.mark.asyncio
    async def test_turn_passes_the_session_cancel_signal_to_the_sdk(self, sessions_dir):
        mgr = SessionManager(sessions_dir)

        class OkAgent:
            def __init__(self):
                self.seen = None

            async def stream_async(self, prompt, **kwargs):
                self.seen = kwargs.get("cancel_signal")
                return
                yield {}

        agent = OkAgent()
        session = Session(_agent=agent)
        mgr._sessions[session.id] = session

        await mgr._run_agent(session, agent, "go")

        assert agent.seen is session._cancel_signal

    @pytest.mark.asyncio
    async def test_turn_passes_limits_and_invocation_context_to_the_sdk(self, sessions_dir):
        from agent_knots import runs

        runs.save(runs.from_dict({"max_turns": 3, "max_total_tokens": 4000}))
        mgr = SessionManager(sessions_dir, persist=False)
        context = object()

        class OkAgent:
            def __init__(self):
                self.kwargs = None

            async def stream_async(self, prompt, **kwargs):
                self.kwargs = kwargs
                return
                yield {}

        agent = OkAgent()
        session = Session(_agent=agent)
        mgr._sessions[session.id] = session

        await mgr._run_agent(session, agent, "go", invocation_context=context)

        assert agent.kwargs["limits"] == {"turns": 3, "total_tokens": 4000}
        assert agent.kwargs["invocation_context"] is context

    @pytest.mark.asyncio
    async def test_sdk_turn_limit_is_enforced_and_reported(self, sessions_dir):
        from strands import Agent

        from agent_knots import runs
        from tests.test_leaner_runs import ScriptedModel, big_tool

        runs.save(runs.from_dict({"max_turns": 1}))
        mgr = SessionManager(sessions_dir, persist=False)
        model = ScriptedModel(calls=2, context=200_000)
        agent = Agent(model=model, tools=[big_tool], callback_handler=None)
        session = Session(_agent=agent)
        mgr._sessions[session.id] = session

        await mgr._run_agent(session, agent, "go")

        assert session.stop_reason == "limit_turns"
        assert session.request_usage["turns"] == 1
        assert session.request_usage["models"]
        assert len(model.seen) == 1
        assert session._last_invocation_context is not None

    @pytest.mark.asyncio
    async def test_nested_turn_adds_usage_to_the_parent_context(self, sessions_dir):
        from strands import Agent

        from agent_knots import runs
        from tests.test_leaner_runs import ScriptedModel

        runs.save(runs.from_dict({"max_turns": 2}))
        mgr = SessionManager(sessions_dir, persist=False)
        parent_agent = Agent(
            model=ScriptedModel(calls=0, context=200_000), callback_handler=None,
        )
        parent = Session(_agent=parent_agent)
        mgr._sessions[parent.id] = parent
        await mgr._run_agent(parent, parent_agent, "parent")
        context = parent._last_invocation_context
        assert context.usage["turns_taken"] == 1

        child_agent = Agent(
            model=ScriptedModel(calls=0, context=200_000), callback_handler=None,
        )
        child = Session(_agent=child_agent)
        mgr._sessions[child.id] = child
        await mgr._run_agent(child, child_agent, "child", invocation_context=context)

        assert context.usage["turns_taken"] == 2
        assert child.request_usage["turns"] == 1
        assert child._last_invocation_context is not context

    async def _spent_parent(self, mgr):
        from strands import Agent

        from agent_knots import runs
        from tests.test_leaner_runs import ScriptedModel

        runs.save(runs.from_dict({"max_turns": 1}))
        parent_agent = Agent(
            model=ScriptedModel(calls=0, context=200_000), callback_handler=None,
        )
        parent = Session(_agent=parent_agent, role="lead")
        mgr._sessions[parent.id] = parent
        await mgr._run_agent(parent, parent_agent, "start")
        context = parent._last_invocation_context
        assert context.usage["turns_taken"] == 1
        return parent, parent_agent, context

    @pytest.mark.asyncio
    async def test_worker_result_survives_a_spent_budget_and_reports_the_limit(self, sessions_dir):
        mgr = SessionManager(sessions_dir, persist=False)
        parent, parent_agent, context = await self._spent_parent(mgr)
        child = Session(
            id="child",
            parent_id=parent.id,
            stop_reason="limit_turns",
            _last_invocation_context=context,
        )
        child._history.append(Event(
            type=EventType.MESSAGE, session_id=child.id, message="worker reply",
        ))
        mgr._sessions[child.id] = child

        await mgr._report_to_parent(child)
        await parent._task

        assert parent.stop_reason == "limit_turns"
        assert "worker reply" in json.dumps(parent_agent.messages)
        assert any(
            event.type == EventType.STATE_CHANGE and "Run limit reached" in event.message
            for event in parent._history
        )

        from agent_knots.session.subagents import (
            build_result,
            child_state,
            final_text,
            format_result,
        )

        assert child_state(child) == "limit"
        result = build_result(child)
        assert result["state"] == "limit"
        assert result["stop_reason"] == "limit_turns"
        assert "stopped at a run limit" in format_result(result)
        assert "Run limit reached" not in final_text(parent)

        await mgr._run_agent(parent, parent_agent, "next user message")
        assert "worker reply" in json.dumps(parent_agent.model.seen[-1])

    @pytest.mark.asyncio
    async def test_message_agent_preserves_the_prompt_when_the_budget_is_spent(self, sessions_dir):
        mgr = SessionManager(sessions_dir, persist=False)
        owner = Session(id="owner")
        mgr._sessions[owner.id] = owner
        child, child_agent, context = await self._spent_parent(mgr)
        child.parent_id = owner.id
        from agent_knots.session.subagents import make_subagent_tools

        tool = next(
            tool for tool in make_subagent_tools(mgr, owner.id)
            if tool.tool_name == "message_agent"
        )
        result = await asyncio.to_thread(
            tool._tool_func,
            child.id,
            "new instruction",
            tool_context=SimpleNamespace(invocation_context=context),
        )
        await child._task

        assert result == {"status": "sent"}
        assert child.stop_reason == "limit_turns"
        assert "new instruction" in json.dumps(child_agent.messages)

    @pytest.mark.asyncio
    async def test_a_new_turn_clears_the_previous_cancel_signal(self, sessions_dir):
        mgr = SessionManager(sessions_dir)

        class OkAgent:
            def __init__(self):
                self.was_set = None

            async def stream_async(self, prompt, **kwargs):
                self.was_set = kwargs["cancel_signal"].is_set()
                return
                yield {}

        agent = OkAgent()
        session = Session(_agent=agent)
        session._cancel_signal.set()
        mgr._sessions[session.id] = session

        await mgr.send(session.id, "go")
        await session._task

        assert agent.was_set is False

    @pytest.mark.asyncio
    async def test_interrupt_nonexistent(self, sessions_dir):
        mgr = SessionManager(sessions_dir)
        with pytest.raises(ValueError, match="not found"):
            await mgr.interrupt("nonexistent")

    @pytest.mark.asyncio
    async def test_interrupt_noop_when_not_running(self, sessions_dir):
        """No task to cancel — should be a no-op, session stays put."""
        mgr = SessionManager(sessions_dir)
        s = Session()
        mgr._sessions[s.id] = s
        await mgr.interrupt(s.id)
        assert s.id in mgr._sessions

    @pytest.mark.asyncio
    async def test_interrupt_cancels_turn_but_keeps_session_alive(self, sessions_dir):
        """Regression guard for the 'stop kills the whole agent' complaint:
        interrupting a running turn must broadcast STATE_CHANGE (not
        ENDED) and leave the session in the manager, so a follow-up
        send() can continue the same conversation — unlike stop(), which
        tears the session down entirely."""
        mgr = SessionManager(sessions_dir)
        s = Session()

        class ForeverAgent:
            async def stream_async(self, prompt, **kwargs):
                while True:
                    await asyncio.sleep(10)
                    yield {}

        s._agent = ForeverAgent()
        mgr._sessions[s.id] = s
        s._task = asyncio.create_task(mgr._run_agent(s, s._agent, "go"))
        await asyncio.sleep(0.05)  # let the task actually start streaming
        assert s.running

        await mgr.interrupt(s.id)

        assert s.id in mgr._sessions
        assert not s.running
        assert s._history[-1].type == EventType.STATE_CHANGE
        assert "Cancelled" in s._history[-1].message
        assert not any(e.type == EventType.ENDED for e in s._history)

    @pytest.mark.asyncio
    async def test_interrupt_lets_the_sdk_end_its_own_stream(self, sessions_dir):
        """Leaving the stream early closed it from another context, which
        logged OpenTelemetry tracebacks on every Stop."""
        mgr = SessionManager(sessions_dir)
        ended = []

        class ChattyAgent:
            async def stream_async(self, prompt, **kwargs):
                try:
                    while not kwargs["cancel_signal"].is_set():
                        await asyncio.sleep(0.01)
                    yield {"data": "late", "delta": {"text": "late"}}
                    ended.append("cleanly")
                except GeneratorExit:
                    ended.append("closed early")
                    raise

        session = Session(_agent=ChattyAgent())
        mgr._sessions[session.id] = session
        session._task = asyncio.create_task(
            mgr._run_agent(session, session._agent, "go"),
        )
        await asyncio.sleep(0.02)

        await mgr.interrupt(session.id)

        assert ended == ["cleanly"]
        assert not any(e.message == "late" for e in session._history)

    @pytest.mark.asyncio
    async def test_cooperative_interrupt_finishes_cleanup_without_forcing_the_task(
        self, sessions_dir,
    ):
        mgr = SessionManager(sessions_dir)

        class CooperativeAgent:
            async def stream_async(self, prompt, **kwargs):
                signal = kwargs["cancel_signal"]
                while not signal.is_set():
                    await asyncio.sleep(0.01)
                return
                yield {}

        session = Session(_agent=CooperativeAgent())
        mgr._sessions[session.id] = session
        session._task = asyncio.create_task(
            mgr._run_agent(session, session._agent, "go"),
        )
        await asyncio.sleep(0.02)

        await mgr.interrupt(session.id)

        assert not session._task.cancelled()
        assert session._history[-1].type == EventType.STATE_CHANGE
        assert "Cancelled" in session._history[-1].message

    @pytest.mark.asyncio
    async def test_last_error_set_when_turn_raises(self, sessions_dir):
        """A turn that ends in an exception sets _last_error so the UI can
        show a red indicator on an errored-but-alive session."""
        mgr = SessionManager(sessions_dir)
        s = Session(mode="agent")

        class BoomAgent:
            async def stream_async(self, prompt, **kwargs):
                raise RuntimeError("kaboom")
                yield {}  # pragma: no cover — makes this an async generator

        s._agent = BoomAgent()
        mgr._sessions[s.id] = s
        s._task = asyncio.create_task(mgr._run_agent(s, s._agent, "go"))
        await asyncio.sleep(0.05)

        assert s._last_error == "kaboom"
        assert s._history[-1].type == EventType.ERROR
        # Session stays alive — error doesn't end it.
        assert s.id in mgr._sessions

    @pytest.mark.asyncio
    async def test_last_error_cleared_on_successful_turn(self, sessions_dir):
        """A clean finish wipes any prior error — the indicator shouldn't
        stay red after the agent recovers."""
        mgr = SessionManager(sessions_dir)
        s = Session(mode="agent")
        s._last_error = "previous boom"

        class OkAgent:
            async def stream_async(self, prompt, **kwargs):
                return
                yield {}  # pragma: no cover — makes this an async generator

        s._agent = OkAgent()
        mgr._sessions[s.id] = s
        s._task = asyncio.create_task(mgr._run_agent(s, s._agent, "go"))
        await asyncio.sleep(0.05)

        assert s._last_error == ""

    @pytest.mark.asyncio
    async def test_send_clears_last_error_before_next_turn(self, sessions_dir):
        """send() is a fresh start — drop the error from the previous
        failed turn before the new one begins."""
        mgr = SessionManager(sessions_dir)
        s = Session(mode="agent")
        s._last_error = "previous boom"

        class HangAgent:
            async def stream_async(self, prompt, **kwargs):
                while True:
                    await asyncio.sleep(10)
                    yield {}

        s._agent = HangAgent()
        mgr._sessions[s.id] = s

        await mgr.send(s.id, "try again")
        await asyncio.sleep(0.05)

        # send() cleared it; the new (hanging) turn hasn't errored.
        assert s._last_error == ""
        assert s.running


class TestProviderResolution:
    """Tests for SessionManager._resolve_provider_for_session — the
    tiered provider lookup: role > workspace > global fallback."""

    def test_no_override_returns_none(self, tmp_path, monkeypatch):
        """No role or workspace provider set → None (fall through to
        global default / env vars)."""
        monkeypatch.setenv("AGENT_KNOTS_HOME", str(tmp_path))
        result = SessionManager._resolve_provider_for_session("", None)
        assert result is None

    def test_role_provider_wins_over_workspace(self, tmp_path, monkeypatch):
        """Role has a provider, workspace has a different one — role
        wins (most specific)."""
        monkeypatch.setenv("AGENT_KNOTS_HOME", str(tmp_path))
        # Set up settings with two provider profiles.
        from agent_knots.settings import AgentSettings, ProviderProfile, Settings
        from agent_knots.settings import save as save_settings
        save_settings(Settings(
            agent=AgentSettings(api_key="global-key"),
            providers=[
                ProviderProfile(name="role-prov", model="role-model", api_key="role-key", base_url="http://role"),
                ProviderProfile(name="ws-prov", model="ws-model", api_key="ws-key", base_url="http://ws"),
            ],
        ))
        # Set up a workspace with a provider.
        from agent_knots.project.models import Project
        from agent_knots.storage import project_store
        store = project_store()
        store.create(Project(id="ws1", name="Test", provider="ws-prov"))
        # Set up a role with a provider.
        from agent_knots.workflows.store import RolesStore
        rs = RolesStore()
        rs.update("reviewer", provider="role-prov")

        result = SessionManager._resolve_provider_for_session("reviewer", "ws1")
        assert result is not None
        model, key, url = result
        assert model == "role-model"
        assert key == "role-key"
        assert url == "http://role"

    def test_workspace_provider_used_when_no_role_override(self, tmp_path, monkeypatch):
        """No role provider set → workspace provider is used."""
        monkeypatch.setenv("AGENT_KNOTS_HOME", str(tmp_path))
        from agent_knots.settings import AgentSettings, ProviderProfile, Settings
        from agent_knots.settings import save as save_settings
        save_settings(Settings(
            agent=AgentSettings(api_key="global-key"),
            providers=[
                ProviderProfile(name="ws-prov", model="ws-model", api_key="ws-key", base_url="http://ws"),
            ],
        ))
        from agent_knots.project.models import Project
        from agent_knots.storage import project_store
        project_store().create(Project(id="ws1", name="Test", provider="ws-prov"))

        result = SessionManager._resolve_provider_for_session("", "ws1")
        assert result is not None
        model, key, url = result
        assert model == "ws-model"
        assert key == "ws-key"
        assert url == "http://ws"

    def test_role_model_overrides_profile_model(self, tmp_path, monkeypatch):
        """A role can pick a provider profile but swap just the model."""
        monkeypatch.setenv("AGENT_KNOTS_HOME", str(tmp_path))
        from agent_knots.settings import AgentSettings, ProviderProfile, Settings
        from agent_knots.settings import save as save_settings
        save_settings(Settings(
            agent=AgentSettings(api_key="global-key"),
            providers=[
                ProviderProfile(name="prov", model="profile-model", api_key="key", base_url="http://prov"),
            ],
        ))
        from agent_knots.workflows.store import RolesStore
        rs = RolesStore()
        rs.update("reviewer", provider="prov", model="custom-model")

        result = SessionManager._resolve_provider_for_session("reviewer", None)
        assert result is not None
        model, key, url = result
        assert model == "custom-model"
        assert key == "key"

    def test_nonexistent_profile_returns_none(self, tmp_path, monkeypatch):
        """Profile name doesn't match any saved profile → None (fall
        through to global)."""
        monkeypatch.setenv("AGENT_KNOTS_HOME", str(tmp_path))
        from agent_knots.project.models import Project
        from agent_knots.storage import project_store
        project_store().create(Project(id="ws1", name="Test", provider="nonexistent"))

        result = SessionManager._resolve_provider_for_session("", "ws1")
        assert result is None


class TestSessionManagerStart:
    """Tests for SessionManager.start() — the core assembly path that had
    zero coverage. No task_description is passed in any of these, so the
    in-process runtime never actually runs the agent loop (no network
    calls); we're only testing that the session gets assembled correctly.
    """

    @pytest.mark.asyncio
    async def test_start_without_api_key_raises(self, sessions_dir, agent_knots_home):
        mgr = SessionManager(sessions_dir)
        with pytest.raises(RuntimeError, match="No API key configured"):
            await mgr.start(model="fake/model", api_key="", base_url="http://fake")

    @pytest.mark.asyncio
    async def test_start_registers_session(self, sessions_dir, agent_knots_home):
        mgr = SessionManager(sessions_dir)
        session = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            runtime_override="inprocess",
        )
        assert session.id in {s.id for s in mgr.active}
        assert session.mode == "agent"
        assert session._agent is not None
        assert session.model == "fake/model"
        await mgr.stop(session.id)

    @pytest.mark.asyncio
    async def test_start_with_a_named_provider_uses_that_profile(self, sessions_dir, agent_knots_home):
        """A plan can pick the provider per task; start(provider=...) runs
        the session on that profile and records its name."""
        from agent_knots.settings import AgentSettings, ProviderProfile, Settings
        from agent_knots.settings import save as save_settings
        save_settings(Settings(
            agent=AgentSettings(api_key="global-key"),
            providers=[
                ProviderProfile(name="primary", model="p/model", api_key="k1", base_url="http://p"),
                ProviderProfile(name="secondary", model="s/model", api_key="k2", base_url="http://s"),
            ],
            default_provider="primary",
        ))
        mgr = SessionManager(sessions_dir)
        picked = await mgr.start(provider="secondary", runtime_override="inprocess")
        assert picked.model == "s/model" and picked.provider_name == "secondary"
        default = await mgr.start(runtime_override="inprocess")
        assert default.provider_name == "primary"
        with pytest.raises(RuntimeError, match="No provider named"):
            await mgr.start(provider="nope", runtime_override="inprocess")
        await mgr.stop(picked.id)
        await mgr.stop(default.id)

    @pytest.mark.asyncio
    async def test_spawn_agent_reaches_the_agent(self, sessions_dir, agent_knots_home):
        """Regression test: make_delegate_tool() used to be appended to the
        tool list *after* Agent(...) was already constructed, so the tool
        never actually reached the agent. Assert on the constructed
        Agent's own tool registry, not the intermediate list."""
        mgr = SessionManager(sessions_dir)
        session = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            runtime_override="inprocess",
        )
        assert "spawn_agent" in session._agent.tool_names
        await mgr.stop(session.id)

    @pytest.mark.asyncio
    async def test_mark_criterion_met_tool_present(self, sessions_dir, agent_knots_home):
        mgr = SessionManager(sessions_dir)
        session = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            runtime_override="inprocess",
        )
        assert "mark_criterion_met" in session._agent.tool_names
        await mgr.stop(session.id)

    @pytest.mark.asyncio
    async def test_disabled_builtin_tool_excluded_from_agent(self, sessions_dir, agent_knots_home):
        """Regression test: ToolRegistry.list_builtin()/list_enabled() used
        to hardcode enabled=True and ignore the disabled-builtins file, so
        disabling a tool had no effect on what the agent actually got."""
        from agent_knots.tools.registry import ToolRegistry
        ToolRegistry().toggle_builtin("shell")

        mgr = SessionManager(sessions_dir)
        session = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            runtime_override="inprocess",
        )
        assert "shell" not in session._agent.tool_names
        # Untouched tool still present — sandboxed to this session's
        # auto-provisioned workdir (see _resolve_working_dir), hence
        # 'editor_tool' rather than the raw 'editor'.
        assert "editor_tool" in session._agent.tool_names
        await mgr.stop(session.id)

    @pytest.mark.asyncio
    async def test_no_working_dir_or_project_gets_a_real_sandboxed_workdir(
        self, sessions_dir, agent_knots_home,
    ):
        """Regression test for a real bug found testing this live: a
        session with no explicit working_dir and no project used to
        resolve to no working directory at all, which meant no sandbox,
        which meant its shell/editor tools fell back to strands_tools'
        raw, unbounded versions — operating on wherever the agent-knots
        server process itself happened to be running from. Confirmed
        live: this wrote a file straight into this project's own repo
        during a Playwright run. Every session must get a real,
        contained directory instead."""
        from agent_knots.config import session_workdir

        mgr = SessionManager(sessions_dir)
        session = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            runtime_override="inprocess",
        )
        assert session.working_dir == str(session_workdir(session.id))
        assert Path(session.working_dir).exists()
        # Sandboxed, not the raw strands_tools versions.
        assert "shell_tool" in session._agent.tool_names
        assert "editor_tool" in session._agent.tool_names
        assert "shell" not in session._agent.tool_names
        assert "editor" not in session._agent.tool_names
        assert session._tree_writer
        await mgr.stop(session.id)

    @pytest.mark.asyncio
    async def test_auto_workdir_actually_confines_the_shell_tool(
        self, sessions_dir, agent_knots_home,
    ):
        """Not just that the tool got swapped — that it actually runs
        rooted at the auto-provisioned directory, same as any other
        sandboxed session."""
        mgr = SessionManager(sessions_dir)
        session = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            runtime_override="inprocess",
        )
        tool_func = session._agent.tool_registry.registry["shell_tool"]._tool_func
        result = tool_func(command="pwd")
        assert result["stdout"].strip() == session.working_dir
        await mgr.stop(session.id)

    @pytest.mark.asyncio
    async def test_each_session_gets_its_own_workdir(self, sessions_dir, agent_knots_home):
        mgr = SessionManager(sessions_dir)
        s1 = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            runtime_override="inprocess",
        )
        s2 = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            runtime_override="inprocess",
        )
        assert s1.working_dir != s2.working_dir
        await mgr.stop(s1.id)
        await mgr.stop(s2.id)

    @pytest.mark.asyncio
    async def test_custom_tool_bound_to_session_workspace(self, sessions_dir, agent_knots_home, tmp_path):
        """Regression test: custom tools used to run subprocess.run() with
        no cwd at all, ignoring the session's workspace entirely."""
        from agent_knots.tools.registry import CustomTool, ToolRegistry

        workspace = tmp_path / "workspace"
        workspace.mkdir()
        ToolRegistry().add_custom(CustomTool(
            name="show_cwd", description="print cwd", command="pwd",
        ))

        mgr = SessionManager(sessions_dir)
        session = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            working_dir=str(workspace),
            runtime_override="inprocess",
        )
        assert "show_cwd" in session._agent.tool_names
        tool_func = session._agent.tool_registry.registry["show_cwd"]._tool_func
        result = tool_func()
        assert result["stdout"].strip() == str(workspace)
        await mgr.stop(session.id)

    @pytest.mark.asyncio
    async def test_start_with_no_task_description_does_not_run_agent(self, sessions_dir, agent_knots_home):
        """Without task_description, InProcessRuntime.start() shouldn't
        spawn the background agent task (which would make a real model
        call)."""
        mgr = SessionManager(sessions_dir)
        session = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            runtime_override="inprocess",
        )
        assert session._task is None
        assert not session.running
        await mgr.stop(session.id)

    @pytest.mark.asyncio
    async def test_start_with_task_id_but_no_prompt_still_runs(self, sessions_dir, agent_knots_home):
        """Regression: a session started via a bare 'Start' button on a
        task (no explicit prompt, task context baked into the system
        prompt instead) used to sit idle forever — 'agent' mode looked
        broken until the user manually intervened. task_id alone must be
        enough to kick off the first turn."""
        from agent_knots.storage import task_store
        from agent_knots.task.models import Task, new_task_id

        task = Task(id=new_task_id(), title="Do the thing")
        task_store().create(task)

        mgr = SessionManager(sessions_dir)
        session = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            task_id=task.id, runtime_override="inprocess",
        )
        assert session._task is not None
        await mgr.stop(session.id)


@pytest.fixture
def git_repo(tmp_path):
    """A git repo with one commit on 'main'."""
    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        subprocess.run(["git", *args], cwd=str(repo), capture_output=True, check=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    (repo / "README.md").write_text("hello\n")
    git("add", "README.md")
    git("commit", "-qm", "initial")
    return repo


class TestSessionBranches:
    """Per-session git branches — see gitutil.ensure_session_branch."""

    @pytest.mark.asyncio
    async def test_skips_when_no_working_dir(self, sessions_dir):
        mgr = SessionManager(sessions_dir)
        result = await mgr._ensure_branch(None, None, "tsk-1", "sess1", False)

        assert result.name is None
        assert result.skipped_reason == "no working directory"

    @pytest.mark.asyncio
    async def test_skips_when_not_a_repo(self, sessions_dir, tmp_path):
        mgr = SessionManager(sessions_dir)
        result = await mgr._ensure_branch(str(tmp_path), None, "tsk-1", "sess1", False)

        assert result.name is None
        assert result.skipped_reason == "not a git repository"

    @pytest.mark.asyncio
    async def test_advisory_session_never_branches(self, sessions_dir, git_repo):
        """An advisory agent shares the writer's working tree, and git
        checkout is process-global — branching would move the writer's
        files too."""
        from agent_knots.gitutil import current_branch

        mgr = SessionManager(sessions_dir)
        result = await mgr._ensure_branch(str(git_repo), None, "tsk-1", "sess1", True)

        assert result.name is None
        assert "advisory" in result.skipped_reason
        assert current_branch(git_repo) == "main"

    @pytest.mark.asyncio
    async def test_stop_releases_the_repo_for_the_next_writer(self, sessions_dir, git_repo):
        mgr = SessionManager(sessions_dir)
        session = Session(id="sess1", working_dir=str(git_repo))
        mgr._sessions[session.id] = session
        mgr._repo_writers[str(git_repo)] = "sess1"

        await mgr.stop(session.id)

        assert str(git_repo) not in mgr._repo_writers

    @pytest.mark.asyncio
    async def test_start_logs_the_branch_to_the_task(
        self, sessions_dir, git_repo, agent_knots_home,
    ):
        """The task YAML is the only durable record of which branch a
        session's work went to — sessions themselves are in-memory."""
        from agent_knots.storage import task_store
        from agent_knots.task.models import Task, new_task_id

        store = task_store()
        task = store.create(Task(id=new_task_id(), title="Branch me"))

        mgr = SessionManager(sessions_dir)
        session = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            task_id=task.id, working_dir=str(git_repo), runtime_override="inprocess",
        )

        entries = [p.entry for p in store.get(task.id).progress]
        assert any(session.branch in e for e in entries)
        await mgr.stop(session.id)


class TestVaultCredentialInjection:
    """A task's required_credentials should reach the shell tool as env
    vars, without the value ever landing in the system prompt or a tool
    result — see vault.store.resolve_env / sandbox_tools.scrub_secrets."""

    @pytest.mark.asyncio
    async def test_credential_reaches_the_shell_tool_scrubbed(
        self, sessions_dir, git_repo, agent_knots_home,
    ):
        from agent_knots.config import vault_dir
        from agent_knots.storage import task_store
        from agent_knots.task.models import Task, new_task_id
        from agent_knots.vault.store import Credential, InjectionTemplate, VaultStore

        vault = VaultStore(vault_dir())
        vault.unlock("passphrase")
        vault.add_credential(Credential(id="gh", value="supersecretvalue"))
        vault.set_template("gh", InjectionTemplate(name="e", env={"GH_TOKEN": "$value"}))

        task = task_store().create(Task(
            id=new_task_id(), title="Needs a credential", required_credentials=["gh"],
        ))

        mgr = SessionManager(sessions_dir, vault=vault)
        session = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            task_id=task.id, working_dir=str(git_repo), runtime_override="inprocess",
        )

        tool_func = session._agent.tool_registry.registry["shell_tool"]._tool_func
        result = tool_func(command="echo $GH_TOKEN")

        assert "supersecretvalue" not in result["stdout"]
        assert "[redacted:GH_TOKEN]" in result["stdout"]
        assert "supersecretvalue" not in session._agent.system_prompt
        await mgr.stop(session.id)

    @pytest.mark.asyncio
    async def test_missing_credential_noted_in_system_prompt_not_raised(
        self, sessions_dir, git_repo, agent_knots_home,
    ):
        from agent_knots.config import vault_dir
        from agent_knots.storage import task_store
        from agent_knots.task.models import Task, new_task_id
        from agent_knots.vault.store import VaultStore

        vault = VaultStore(vault_dir())  # never unlocked

        task = task_store().create(Task(
            id=new_task_id(), title="Needs a credential", required_credentials=["gh"],
        ))

        mgr = SessionManager(sessions_dir, vault=vault)
        session = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            task_id=task.id, working_dir=str(git_repo), runtime_override="inprocess",
        )

        assert "Unavailable credentials" in session._agent.system_prompt
        assert "gh" in session._agent.system_prompt
        await mgr.stop(session.id)

    @pytest.mark.asyncio
    async def test_no_vault_configured_is_a_silent_noop(
        self, sessions_dir, git_repo, agent_knots_home,
    ):
        """SessionManager(vault=None) is the default every existing test
        and CLI vault command relies on — required_credentials must not
        crash a session that has no vault to resolve them from."""
        from agent_knots.storage import task_store
        from agent_knots.task.models import Task, new_task_id

        task = task_store().create(Task(
            id=new_task_id(), title="Needs a credential", required_credentials=["gh"],
        ))

        mgr = SessionManager(sessions_dir)
        session = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            task_id=task.id, working_dir=str(git_repo), runtime_override="inprocess",
        )

        assert "Unavailable credentials" not in session._agent.system_prompt
        await mgr.stop(session.id)


async def _wait_until(condition, timeout=2.0):
    """Poll condition() until it's true, yielding to the event loop
    between checks — needed throughout this class since the whole point
    of the deferred-side-effects design is that they run on a *later*
    event loop iteration, not synchronously within the tool call."""
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        if condition():
            return True
        await asyncio.sleep(0.02)
    return False


class TestAgentToolTriggeredLifecycle:
    """update_task_status/log_progress, called by the agent itself, must
    trigger the same auto-stop / role-trigger side effects a human
    changing status via the web PATCH already gets — see
    task/tools.py's make_session_aware_task_tools and
    task/lifecycle.py. Two things had to be gotten right, both only
    caught by testing against a real model (see
    test_status_change_side_effects_work_when_tool_runs_off_thread
    below for the second one, reproduced without needing a real model):

    1. A session marking its *own* task done must be able to stop
       itself without deadlocking (a task cannot cancel-and-await
       itself) — the whole side-effect runs as a separate scheduled
       coroutine rather than being awaited inline from the tool call.
    2. Strands runs synchronous tool functions via asyncio.to_thread —
       a worker thread with no running event loop of its own — so
       asyncio.create_task() from inside the tool call silently does
       nothing. Scheduling has to go through
       asyncio.run_coroutine_threadsafe(coro, loop) with a loop
       captured back when the session started, on the main thread.
    """

    @pytest.mark.asyncio
    async def test_marking_own_task_done_via_tool_stops_the_session(
        self, sessions_dir, agent_knots_home,
    ):
        from agent_knots.storage import task_store
        from agent_knots.task.models import ReviewGate, Task, new_task_id

        task = task_store().create(Task(
            id=new_task_id(), title="Self-stop test", review_gate=ReviewGate.NONE,
        ))
        mgr = SessionManager(sessions_dir)
        session = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            task_id=task.id, runtime_override="inprocess",
        )
        session_id = session.id

        tool_func = session._agent.tool_registry.registry["update_task_status"]._tool_func
        # The tool call itself must return normally — not hang, not raise —
        # even though it's about to trigger its own session's shutdown.
        result = tool_func(task_id=task.id, status="done")
        assert result["status"] == "done"

        stopped = await _wait_until(lambda: mgr.get(session_id) is None)
        assert stopped, "session should have been auto-stopped shortly after"

    @pytest.mark.asyncio
    async def test_status_change_side_effects_work_when_tool_runs_off_thread(
        self, sessions_dir, agent_knots_home,
    ):
        """Regression test for a real bug, only caught by testing against
        a real model: asyncio.create_task() from inside a tool call
        silently did nothing (logged as "coroutine was never awaited",
        no exception, no side effect), because Strands actually executes
        synchronous tool functions via asyncio.to_thread — a worker
        thread with no running event loop of its own. Calling the tool
        directly from this test coroutine (which has its own running
        loop) would mask that entirely, exactly like the test above did
        before this was found — so this one reproduces the same
        off-thread execution context Strands actually uses.
        """
        from agent_knots.storage import task_store
        from agent_knots.task.models import ReviewGate, Task, new_task_id

        task = task_store().create(Task(
            id=new_task_id(), title="Off-thread self-stop", review_gate=ReviewGate.NONE,
        ))
        mgr = SessionManager(sessions_dir)
        session = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            task_id=task.id, runtime_override="inprocess",
        )
        session_id = session.id

        tool_func = session._agent.tool_registry.registry["update_task_status"]._tool_func
        result = await asyncio.to_thread(tool_func, task_id=task.id, status="done")
        assert result["status"] == "done"

        stopped = await _wait_until(lambda: mgr.get(session_id) is None)
        assert stopped, "auto-stop must fire even when the tool call itself ran off-thread"

    @pytest.mark.asyncio
    async def test_log_progress_status_change_also_triggers_auto_stop(
        self, sessions_dir, agent_knots_home,
    ):
        from agent_knots.storage import task_store
        from agent_knots.task.models import ReviewGate, Task, new_task_id

        task = task_store().create(Task(
            id=new_task_id(), title="Log-progress self-stop", review_gate=ReviewGate.NONE,
        ))
        mgr = SessionManager(sessions_dir)
        session = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            task_id=task.id, runtime_override="inprocess",
        )
        session_id = session.id

        tool_func = session._agent.tool_registry.registry["log_progress"]._tool_func
        result = tool_func(task_id=task.id, entry="Finished the work.", status="done")
        assert result["status"] == "done"

        stopped = await _wait_until(lambda: mgr.get(session_id) is None)
        assert stopped

    @pytest.mark.asyncio
    async def test_non_terminal_status_does_not_stop_the_session(
        self, sessions_dir, agent_knots_home,
    ):
        from agent_knots.storage import task_store
        from agent_knots.task.models import Task, new_task_id

        task = task_store().create(Task(id=new_task_id(), title="Still going"))
        mgr = SessionManager(sessions_dir)
        session = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            task_id=task.id, runtime_override="inprocess",
        )
        session_id = session.id

        tool_func = session._agent.tool_registry.registry["update_task_status"]._tool_func
        tool_func(task_id=task.id, status="blocked")

        # Give any (wrongly) scheduled side effect a chance to run, then
        # confirm it didn't.
        await asyncio.sleep(0.1)
        assert mgr.get(session_id) is not None
        await mgr.stop(session_id)

    @pytest.mark.asyncio
    async def test_refused_transition_does_not_schedule_anything(
        self, sessions_dir, agent_knots_home,
    ):
        """An error result (e.g. 'done' refused for unmet criteria) must
        not schedule side effects for a status change that never
        actually happened."""
        from agent_knots.storage import task_store
        from agent_knots.task.models import Task, new_task_id

        task = task_store().create(Task(
            id=new_task_id(), title="Has unmet criteria",
            acceptance_criteria=["Must actually work"],
        ))
        mgr = SessionManager(sessions_dir)
        session = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            task_id=task.id, runtime_override="inprocess",
        )
        session_id = session.id

        tool_func = session._agent.tool_registry.registry["update_task_status"]._tool_func
        result = tool_func(task_id=task.id, status="done")
        assert "error" in result

        await asyncio.sleep(0.1)
        assert mgr.get(session_id) is not None
        await mgr.stop(session_id)

    @pytest.mark.asyncio
    async def test_setting_the_same_status_does_not_schedule_anything(
        self, sessions_dir, agent_knots_home,
    ):
        from agent_knots.storage import task_store
        from agent_knots.task.models import Task, new_task_id

        task = task_store().create(Task(id=new_task_id(), title="No-op status set"))
        mgr = SessionManager(sessions_dir)
        session = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            task_id=task.id, runtime_override="inprocess",
        )
        session_id = session.id

        tool_func = session._agent.tool_registry.registry["update_task_status"]._tool_func
        # Task was auto-assigned to in_progress on session start — setting
        # the same status again should be a no-op for side effects too.
        result = tool_func(task_id=task.id, status="in_progress")
        assert result["status"] == "in_progress"

        await asyncio.sleep(0.1)
        assert mgr.get(session_id) is not None
        await mgr.stop(session_id)

    @pytest.mark.asyncio
    async def test_tool_triggered_status_change_fires_role_triggers(
        self, sessions_dir, agent_knots_home, git_repo, monkeypatch,
    ):
        """The same tool call that stops the writer must also be able to
        fire a newly-enabled advisory role — matching the HTTP PATCH
        path's behavior exactly."""
        from agent_knots.storage import task_store
        from agent_knots.task.models import Task, new_task_id
        from agent_knots.workflows.store import RolesStore

        # The role-fired session resolves its own provider config from
        # scratch (it isn't handed the writer's start() kwargs) — needs
        # env vars, same as the equivalent HTTP-path tests.
        monkeypatch.setenv("AGENT_KNOTS_API_KEY", "sk-fake")
        monkeypatch.setenv("AGENT_KNOTS_MODEL", "fake/model")
        monkeypatch.setenv("AGENT_KNOTS_BASE_URL", "http://fake-does-not-exist.invalid")

        RolesStore().update("reviewer", enabled=True)

        task = task_store().create(Task(id=new_task_id(), title="Needs review"))
        mgr = SessionManager(sessions_dir)
        session = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            task_id=task.id, working_dir=str(git_repo), runtime_override="inprocess",
        )

        tool_func = session._agent.tool_registry.registry["update_task_status"]._tool_func
        tool_func(task_id=task.id, status="review")

        fired = await _wait_until(
            lambda: any(
                s.task_id == task.id and s.advisory for s in mgr.active
            )
        )
        assert fired, "the reviewer role should have fired from the tool-triggered transition"

        for s in list(mgr.active):
            await mgr.stop(s.id)

    @pytest.mark.asyncio
    async def test_plain_module_level_tools_are_unaffected(self, sessions_dir, agent_knots_home):
        """The original, session-agnostic update_task_status/log_progress
        must keep working exactly as before for any caller that isn't
        going through a session (e.g. tests, or a disabled-tool
        fallback) — the refactor only added a session-aware wrapper
        around them, it didn't change their own behavior."""
        from agent_knots.storage import task_store
        from agent_knots.task.models import Task, new_task_id
        from agent_knots.task.tools import _log_progress_impl, _update_task_status_impl

        task = task_store().create(Task(id=new_task_id(), title="Direct call"))
        result = _update_task_status_impl(task.id, "blocked")
        assert result["status"] == "blocked"
        result2 = _log_progress_impl(task.id, "did a thing", status="in_progress")
        assert result2["status"] == "in_progress"


class TestReasoningEvents:
    """Models that send reasoning in a separate field (Qwen via llama.cpp's
    `reasoning_content`) reach us as Strands reasoning events; they used to
    be dropped, so nothing showed while the model thought."""

    def test_reasoning_chunk_becomes_a_thinking_event(self):
        from agent_knots.events import EventType

        chunk = {"reasoningText": "Let me look at color.ts first.", "delta": {}, "reasoning": True}
        evt = SessionManager._chunk_to_event("s1", chunk, {})
        assert evt is not None
        assert evt.type == EventType.THINKING
        assert evt.message == "Let me look at color.ts first."

    def test_empty_reasoning_chunk_is_ignored(self):
        chunk = {"reasoningText": "", "delta": {}, "reasoning": True}
        assert SessionManager._chunk_to_event("s1", chunk, {}) is None
