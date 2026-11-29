"""Tests for session persistence: SessionRecorder, startup recovery, and
SessionManager writing sessions + transcripts to state.db."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from agent_knots.config import db_path
from agent_knots.events import Event, EventType, serialize_event
from agent_knots.session.manager import SessionManager
from agent_knots.session.persist import (
    ENDED,
    LIVE,
    SessionRecorder,
    get_events,
    get_session_row,
    recover_interrupted,
)
from agent_knots.storage import reset_stores, session_recorder, wastebin_store
from agent_knots.storage.db import get_connection


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_KNOTS_HOME", str(tmp_path))
    reset_stores()
    from agent_knots.session.runtime import set_runtime_type
    set_runtime_type("inprocess")
    yield tmp_path
    reset_stores()


@pytest.fixture
def sessions_dir():
    with tempfile.TemporaryDirectory() as d:
        yield Path(d)


def _event(session_id: str, message: str, kind: EventType = EventType.MESSAGE) -> dict:
    return serialize_event(Event(type=kind, session_id=session_id, message=message))


def _dead_pid() -> int:
    """A pid that belonged to a process that has already exited."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def _meta(session_id: str, pid: int, **extra) -> dict:
    return {"id": session_id, "name": "quiet-heron", "model": "m", "mode": "agent",
            "started_at": 1000.0, "tokens_used": 42, "pid": pid, **extra}


class TestRecorder:
    def test_events_are_written_in_order(self, home):
        rec = SessionRecorder(db_path())
        for i in range(5):
            rec.record_event("s1", _event("s1", f"m{i}"))
        assert rec.flush()
        assert [e["message"] for e in get_events(db_path(), "s1")] == ["m0", "m1", "m2", "m3", "m4"]
        rec.close()

    def test_events_are_kept_per_session(self, home):
        rec = SessionRecorder(db_path())
        rec.record_event("a", _event("a", "for a"))
        rec.record_event("b", _event("b", "for b"))
        rec.flush()
        assert [e["message"] for e in get_events(db_path(), "a")] == ["for a"]
        assert [e["message"] for e in get_events(db_path(), "b")] == ["for b"]
        rec.close()

    def test_snapshot_upserts(self, home):
        rec = SessionRecorder(db_path())
        rec.record_snapshot("s1", _meta("s1", 1, task_id="t1"))
        rec.flush()
        row = get_session_row(db_path(), "s1")
        assert row["state"] == LIVE
        assert row["task_id"] == "t1"
        assert row["data"]["tokens_used"] == 42

        rec.record_snapshot(
            "s1", _meta("s1", 1, task_id="t1", tokens_used=99), state=ENDED, ended_at=2000.0,
        )
        rec.flush()
        row = get_session_row(db_path(), "s1")
        assert row["state"] == ENDED
        assert row["ended_at"] == 2000.0
        assert row["data"]["tokens_used"] == 99
        rec.close()

    def test_many_events_batch_correctly(self, home):
        rec = SessionRecorder(db_path(), max_batch=7)
        for i in range(100):
            rec.record_event("s1", _event("s1", str(i)))
        rec.flush()
        assert len(get_events(db_path(), "s1")) == 100
        rec.close()

    def test_record_after_close_is_a_no_op(self, home):
        rec = SessionRecorder(db_path())
        rec.close()
        rec.record_event("s1", _event("s1", "late"))
        rec.close()  # idempotent
        assert get_events(db_path(), "s1") == []

    def test_unserializable_event_data_does_not_raise(self, home):
        rec = SessionRecorder(db_path())
        rec.record_event("s1", {"type": "message", "data": {"obj": object()}})
        rec.flush()
        assert len(get_events(db_path(), "s1")) == 1
        rec.close()


class TestRecovery:
    def _seed_live(self, session_id: str, pid: int, **meta) -> None:
        rec = session_recorder()
        rec.record_snapshot(session_id, _meta(session_id, pid, **meta))
        rec.record_event(session_id, _event(session_id, "hello"))
        rec.record_event(session_id, _event(session_id, "working"))
        rec.flush()

    def test_live_session_from_dead_process_becomes_interrupted(self, home):
        self._seed_live("s1", _dead_pid(), branch="knots/s1", working_dir="/tmp/x")
        assert recover_interrupted(db_path()) == ["s1"]

        entry = wastebin_store().get("s1")
        assert entry is not None
        assert entry.ended_reason == "interrupted"
        assert entry.name == "quiet-heron"
        assert entry.branch == "knots/s1"
        assert entry.tokens_used == 42

        row = get_session_row(db_path(), "s1")
        assert row["state"] == ENDED

        history = wastebin_store().get_history("s1")
        assert [e["message"] for e in history[:2]] == ["hello", "working"]
        assert history[-1]["type"] == "ended"
        assert "knots/s1" in history[-1]["message"]

    def test_recovery_is_idempotent(self, home):
        self._seed_live("s1", _dead_pid())
        assert recover_interrupted(db_path()) == ["s1"]
        assert recover_interrupted(db_path()) == []
        assert sum(1 for e in wastebin_store().get_history("s1") if e["type"] == "ended") == 1

    def test_session_owned_by_a_running_process_is_left_alone(self, home):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self._seed_live("s1", proc.pid)
            assert recover_interrupted(db_path()) == []
            assert get_session_row(db_path(), "s1")["state"] == LIVE
            assert wastebin_store().get("s1") is None
        finally:
            proc.kill()
            proc.wait()

    def test_row_with_our_own_pid_is_stale_and_recovered(self, home):
        """Recovery runs at launch, before this process starts any
        session, so a row carrying our pid came from a previous process
        that happened to have the same pid."""
        import os
        self._seed_live("s1", os.getpid())
        assert recover_interrupted(db_path()) == ["s1"]

    def test_ended_sessions_are_not_touched(self, home):
        rec = session_recorder()
        rec.record_snapshot("s1", _meta("s1", _dead_pid()), state=ENDED, ended_at=5.0)
        rec.flush()
        assert recover_interrupted(db_path()) == []


class TestManagerPersistence:
    @pytest.mark.asyncio
    async def test_session_and_events_are_recorded_while_live(self, home, sessions_dir):
        mgr = SessionManager(sessions_dir)
        session = await mgr.start(model="fake/model", api_key="k", base_url="http://fake",
                                  runtime_override="inprocess")
        session._broadcast(Event(type=EventType.MESSAGE, session_id=session.id, message="streamed"))
        session_recorder().flush()

        row = get_session_row(db_path(), session.id)
        assert row["state"] == LIVE
        assert row["data"]["name"] == session.name
        assert row["data"]["model"] == "fake/model"
        assert "streamed" in [e["message"] for e in get_events(db_path(), session.id)]
        await mgr.stop(session.id)

    @pytest.mark.asyncio
    async def test_stop_ends_row_and_history_comes_from_db(self, home, sessions_dir):
        mgr = SessionManager(sessions_dir)
        session = await mgr.start(model="fake/model", api_key="k", base_url="http://fake",
                                  runtime_override="inprocess")
        session._broadcast(Event(type=EventType.MESSAGE, session_id=session.id, message="did work"))
        await mgr.stop(session.id)

        row = get_session_row(db_path(), session.id)
        assert row["state"] == ENDED
        assert row["ended_at"] is not None

        entry = wastebin_store().get(session.id)
        assert entry.ended_reason == "stopped"
        history = wastebin_store().get_history(session.id)
        messages = [e["message"] for e in history]
        assert "did work" in messages
        assert history[-1]["type"] == "ended"
        # The transcript lives in the DB now, not a side JSON file.
        assert not wastebin_store()._history_path(session.id).exists()

    @pytest.mark.asyncio
    async def test_unstopped_session_survives_a_restart(self, home, sessions_dir):
        """The bug this exists for: a session that was never stopped
        vanished, transcript and all, when the server restarted."""
        mgr = SessionManager(sessions_dir)
        session = await mgr.start(model="fake/model", api_key="k", base_url="http://fake",
                                  runtime_override="inprocess")
        session._broadcast(
            Event(type=EventType.MESSAGE, session_id=session.id, message="before crash"),
        )
        session_recorder().flush()
        sid = session.id

        # Simulate the process dying: drop everything in memory and
        # reattribute the row to a pid that no longer exists.
        conn = get_connection(db_path())
        raw = conn.execute("SELECT data FROM sessions WHERE id=?", (sid,)).fetchone()[0]
        data = json.loads(raw)
        data["pid"] = _dead_pid()
        conn.execute("UPDATE sessions SET data=? WHERE id=?", (json.dumps(data), sid))
        conn.commit()
        mgr._sessions.clear()
        reset_stores()

        assert recover_interrupted(db_path()) == [sid]
        entry = wastebin_store().get(sid)
        assert entry.ended_reason == "interrupted"
        assert "before crash" in [e["message"] for e in wastebin_store().get_history(sid)]

    @pytest.mark.asyncio
    async def test_persist_false_keeps_manager_in_memory(self, home, sessions_dir):
        mgr = SessionManager(sessions_dir, persist=False)
        session = await mgr.start(model="fake/model", api_key="k", base_url="http://fake",
                                  runtime_override="inprocess")
        session._broadcast(Event(type=EventType.MESSAGE, session_id=session.id, message="x"))
        await mgr.stop(session.id)
        assert get_session_row(db_path(), session.id) is None
        # Falls back to the legacy JSON history so the transcript isn't lost.
        assert "x" in [e["message"] for e in wastebin_store().get_history(session.id)]

    @pytest.mark.asyncio
    async def test_wastebin_delete_removes_stored_transcript(self, home, sessions_dir):
        mgr = SessionManager(sessions_dir)
        session = await mgr.start(model="fake/model", api_key="k", base_url="http://fake",
                                  runtime_override="inprocess")
        await mgr.stop(session.id)
        assert get_events(db_path(), session.id)
        wastebin_store().delete(session.id)
        assert get_events(db_path(), session.id) == []
        assert get_session_row(db_path(), session.id) is None


class TestHistoryApi:
    @pytest.mark.asyncio
    async def test_history_lists_ended_sessions_with_reason(self, home, sessions_dir):
        from agent_knots.cockpit.web.auth import load_or_create_token
        from agent_knots.cockpit.web.server import create_app
        from agent_knots.config import cockpit_token_file

        token = load_or_create_token(cockpit_token_file())
        mgr = SessionManager(sessions_dir)
        stopped = await mgr.start(model="fake/model", api_key="k", base_url="http://fake",
                                  runtime_override="inprocess")
        await mgr.stop(stopped.id)
        TestRecovery()._seed_live("crashed", _dead_pid())
        recover_interrupted(db_path())

        app = create_app(mgr)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            c.cookies.set("agent-knots-session", token)
            resp = await c.get("/api/agents/history")
            assert resp.status_code == 200
            reasons = {a["id"]: a["ended_reason"] for a in resp.json()["agents"]}
            assert reasons[stopped.id] == "stopped"
            assert reasons["crashed"] == "interrupted"

            detail = await c.get("/api/agent/crashed")
            assert detail.status_code == 200
            assert detail.json()["running"] is False


@pytest.fixture
def git_repo(tmp_path):
    """A git repo with one commit on 'main'."""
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


class TestLeftoverWork:
    """An ended session's unreviewed work stays uncommitted on its branch.
    After a restart nothing owns the repo, so a new session must not
    silently carry those files onto its own branch."""

    @pytest.mark.asyncio
    async def test_in_place_fallback_does_not_branch_over_a_dirty_tree(
        self, home, sessions_dir, git_repo, monkeypatch,
    ):
        """When worktrees aren't available, sessions check branches out in
        place; a new one must not carry another session's files along."""
        from agent_knots.gitutil import BranchResult, current_branch
        from agent_knots.session import manager as manager_mod

        async def no_worktrees(*_a, **_k):
            return BranchResult(skipped_reason="worktree add failed: unsupported")

        monkeypatch.setattr(manager_mod, "ensure_worktree_async", no_worktrees)
        mgr = SessionManager(sessions_dir)
        first = await mgr._ensure_branch(str(git_repo), None, None, "old1", False)
        assert first.worktree is None and first.name
        (git_repo / "agent_work.txt").write_text("unreviewed\n")
        mgr._repo_writers.clear()  # what a restart looks like

        result = await mgr._ensure_branch(str(git_repo), None, None, "new2", False)

        assert result.name is None
        assert first.name in result.skipped_reason
        assert current_branch(git_repo) == first.name

    @pytest.mark.asyncio
    async def test_clean_leftover_branch_does_not_block(self, home, sessions_dir, git_repo):
        mgr = SessionManager(sessions_dir)
        await mgr._ensure_branch(str(git_repo), None, None, "old1", False)
        mgr._repo_writers.clear()

        result = await mgr._ensure_branch(str(git_repo), None, None, "new2", False)

        assert result.skipped_reason is None
        assert result.name == "knots/session-new2"

    @pytest.mark.asyncio
    async def test_resuming_the_same_task_continues_on_its_dirty_branch(
        self, home, sessions_dir, git_repo,
    ):
        from agent_knots.storage import task_store
        from agent_knots.task.models import Task

        task_store().create(Task(id="tsk-9", title="Persist transcripts"))
        mgr = SessionManager(sessions_dir)
        first = await mgr._ensure_branch(str(git_repo), None, "tsk-9", "old1", False)
        (git_repo / "agent_work.txt").write_text("unreviewed\n")
        mgr._repo_writers.clear()

        again = await mgr._ensure_branch(str(git_repo), None, "tsk-9", "new2", False)

        assert again.skipped_reason is None
        assert again.name == first.name


class TestRecoveryMessage:
    def _seed(self, git_repo, branch: str) -> None:
        rec = session_recorder()
        rec.record_snapshot("s1", _meta("s1", _dead_pid(), branch=branch,
                                        working_dir=str(git_repo)))
        rec.flush()

    def test_mentions_uncommitted_changes_when_tree_is_dirty(self, home, git_repo):
        subprocess.run(["git", "checkout", "-qb", "knots/session-s1"], cwd=git_repo, check=True)
        (git_repo / "agent_work.txt").write_text("unreviewed\n")
        self._seed(git_repo, "knots/session-s1")

        recover_interrupted(db_path())
        ended = wastebin_store().get_history("s1")[-1]
        assert "uncommitted changes on branch knots/session-s1" in ended["message"]
        assert ended["data"]["uncommitted"] is True

    def test_clean_branch_is_just_kept(self, home, git_repo):
        subprocess.run(["git", "checkout", "-qb", "knots/session-s1"], cwd=git_repo, check=True)
        self._seed(git_repo, "knots/session-s1")

        recover_interrupted(db_path())
        ended = wastebin_store().get_history("s1")[-1]
        assert "branch knots/session-s1 is kept" in ended["message"]
        assert ended["data"]["uncommitted"] is False


class TestSavedConversations:
    def test_binary_content_round_trips(self, home):
        from agent_knots.session.persist import get_messages

        png = b"\x89PNG\r\n\x1a\n\x00binary"
        convo = [{"role": "user", "content": [
            {"text": "what's in this image?"},
            {"image": {"format": "png", "source": {"bytes": png}}},
        ]}]
        rec = SessionRecorder(db_path())
        rec.record_messages("s1", convo)
        rec.flush()

        restored = get_messages(db_path(), "s1")

        assert restored == convo
        assert isinstance(restored[0]["content"][1]["image"]["source"]["bytes"], bytes)
        rec.close()
