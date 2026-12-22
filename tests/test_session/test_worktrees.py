"""Per-session git worktrees and readable branch names.

Writers work in their own worktree under config.worktrees_dir(), so the
user's checkout never moves and agents on different tasks never share a
working tree."""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

import pytest

from agent_knots.gitutil import (
    adhoc_branch_name,
    branch_exists,
    current_branch,
    is_linked_worktree,
    task_branch_name,
    worktree_for_branch,
)
from agent_knots.session.manager import Session, SessionManager
from agent_knots.storage import reset_stores, task_store
from agent_knots.task.models import Task, new_task_id


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_KNOTS_HOME", str(tmp_path / "home"))
    reset_stores()
    from agent_knots.session.runtime import set_runtime_type
    set_runtime_type("inprocess")
    yield tmp_path / "home"
    reset_stores()


@pytest.fixture
def sessions_dir():
    with tempfile.TemporaryDirectory() as d:
        yield Path(d)


@pytest.fixture
def git_repo(tmp_path):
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


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, check=True)


class TestBranchNames:
    def test_task_branch_is_the_title(self):
        assert task_branch_name("Persist transcripts as they stream!") == \
            "knots/persist-transcripts-as-they-stream"

    def test_task_branch_cuts_at_a_word(self):
        name = task_branch_name(
            "Backfill session rows for every historical playground run, including archived ones",
        )
        assert name == "knots/backfill-session-rows-for-every-historical"

    def test_blank_title_still_gets_a_name(self):
        assert task_branch_name("🙂") == "knots/task"

    def test_adhoc_branch_is_agent_name_plus_prompt(self):
        assert adhoc_branch_name("witty-sparrow", "Write a proof file") == \
            "knots/witty-sparrow-write-a-proof-file"
        assert adhoc_branch_name("witty-sparrow", "") == "knots/witty-sparrow"


class TestWorktrees:
    @pytest.mark.asyncio
    async def test_writer_gets_a_worktree_and_main_checkout_stays_put(
        self, home, sessions_dir, git_repo,
    ):
        mgr = SessionManager(sessions_dir)
        result = await mgr._ensure_branch(
            str(git_repo), None, None, "s1", False, session_name="witty-sparrow", prompt="fix it",
        )

        assert result.name == "knots/witty-sparrow-fix-it"
        assert result.created and result.worktree_created
        wt = Path(result.worktree)
        assert wt.is_dir() and is_linked_worktree(wt)
        assert str(wt).startswith(str(home / "worktrees"))
        assert current_branch(wt) == result.name
        assert current_branch(git_repo) == "main"

    @pytest.mark.asyncio
    async def test_two_tasks_in_one_repo_get_separate_worktrees(self, home, sessions_dir, git_repo):
        a = task_store().create(Task(id=new_task_id(), title="First thing"))
        b = task_store().create(Task(id=new_task_id(), title="Second thing"))
        mgr = SessionManager(sessions_dir)

        ra = await mgr._ensure_branch(str(git_repo), None, a.id, "s1", False)
        mgr._sessions["s1"] = Session(id="s1", branch=ra.name, working_dir=ra.worktree)
        rb = await mgr._ensure_branch(str(git_repo), None, b.id, "s2", False)

        assert ra.skipped_reason is None and rb.skipped_reason is None
        assert ra.worktree != rb.worktree
        (Path(ra.worktree) / "a.txt").write_text("a\n")
        assert not (Path(rb.worktree) / "a.txt").exists()
        assert not (git_repo / "a.txt").exists()

    @pytest.mark.asyncio
    async def test_branch_name_is_stored_on_the_task(self, home, sessions_dir, git_repo):
        task = task_store().create(Task(id=new_task_id(), title="Persist transcripts"))
        mgr = SessionManager(sessions_dir)
        result = await mgr._ensure_branch(str(git_repo), None, task.id, "s1", False)
        assert result.name == "knots/persist-transcripts"
        assert task_store().get(task.id).branch == "knots/persist-transcripts"

    @pytest.mark.asyncio
    async def test_resuming_a_task_reuses_its_branch_and_worktree(
        self, home, sessions_dir, git_repo,
    ):
        task = task_store().create(Task(id=new_task_id(), title="Resume me"))
        mgr = SessionManager(sessions_dir)
        first = await mgr._ensure_branch(str(git_repo), None, task.id, "s1", False)
        (Path(first.worktree) / "work.txt").write_text("in progress\n")

        second = await mgr._ensure_branch(str(git_repo), None, task.id, "s2", False)

        assert second.name == first.name
        assert second.worktree == first.worktree
        assert second.created is False and second.worktree_created is False
        assert (Path(second.worktree) / "work.txt").read_text() == "in progress\n"

    @pytest.mark.asyncio
    async def test_a_same_named_task_gets_a_distinct_branch(self, home, sessions_dir, git_repo):
        a = task_store().create(Task(id=new_task_id(), title="Fix login"))
        b = task_store().create(Task(id=new_task_id(), title="Fix login"))
        mgr = SessionManager(sessions_dir)
        ra = await mgr._ensure_branch(str(git_repo), None, a.id, "s1", False)
        rb = await mgr._ensure_branch(str(git_repo), None, b.id, "s2", False)
        assert (ra.name, rb.name) == ("knots/fix-login", "knots/fix-login-2")

    @pytest.mark.asyncio
    async def test_second_live_writer_on_the_same_task_is_refused(
        self, home, sessions_dir, git_repo,
    ):
        task = task_store().create(Task(id=new_task_id(), title="Busy"))
        mgr = SessionManager(sessions_dir)
        first = await mgr._ensure_branch(str(git_repo), None, task.id, "s1", False)
        mgr._sessions["s1"] = Session(id="s1", branch=first.name, working_dir=first.worktree)

        second = await mgr._ensure_branch(str(git_repo), None, task.id, "s2", False)

        assert second.name is None
        assert "already checked out by session s1" in second.skipped_reason

    @pytest.mark.asyncio
    async def test_legacy_task_branch_is_still_resumed(self, home, sessions_dir, git_repo):
        """Tasks from before Task.branch keep their hash-suffixed branch."""
        from agent_knots.gitutil import session_branch_name

        task = task_store().create(Task(id=new_task_id(), title="Old task"))
        legacy = session_branch_name(task.id, task.title, "")
        _git(git_repo, "branch", legacy)
        mgr = SessionManager(sessions_dir)

        result = await mgr._ensure_branch(str(git_repo), None, task.id, "s1", False)

        assert result.name == legacy

    @pytest.mark.asyncio
    async def test_branch_checked_out_in_main_repo_is_used_where_it_is(
        self, home, sessions_dir, git_repo,
    ):
        """A pre-worktree session left its branch checked out in the user's
        repo; git can't check it out twice, so the session works there."""
        task = task_store().create(Task(id=new_task_id(), title="Old", branch="knots/old"))
        _git(git_repo, "checkout", "-qb", "knots/old")
        mgr = SessionManager(sessions_dir)

        result = await mgr._ensure_branch(str(git_repo), None, task.id, "s1", False)

        assert result.name == "knots/old"
        assert Path(result.worktree).resolve() == git_repo.resolve()
        assert result.worktree_created is False

    @pytest.mark.asyncio
    async def test_advisory_session_reads_the_writers_worktree(self, home, sessions_dir, git_repo):
        task = task_store().create(Task(id=new_task_id(), title="Review me"))
        mgr = SessionManager(sessions_dir)
        writer = await mgr._ensure_branch(str(git_repo), None, task.id, "s1", False)

        advisory = await mgr._ensure_branch(str(git_repo), None, task.id, "s2", True)

        assert advisory.name is None
        assert advisory.worktree == writer.worktree


class TestTeardown:
    async def _session(self, mgr, git_repo, sid="s1"):
        result = await mgr._ensure_branch(
            str(git_repo), None, None, sid, False, session_name="agent",
        )
        session = Session(
            id=sid, working_dir=result.worktree, branch=result.name,
            branch_created=result.created, branch_base="main",
            worktree_created=result.worktree_created,
        )
        mgr._sessions[sid] = session
        return session

    @pytest.mark.asyncio
    async def test_stop_removes_an_empty_worktree_and_branch(self, home, sessions_dir, git_repo):
        mgr = SessionManager(sessions_dir)
        s = await self._session(mgr, git_repo)
        wt, branch = Path(s.working_dir), s.branch

        await mgr.stop(s.id)

        assert not wt.exists()
        assert not branch_exists(git_repo, branch)
        assert current_branch(git_repo) == "main"

    @pytest.mark.asyncio
    async def test_stop_keeps_uncommitted_work(self, home, sessions_dir, git_repo):
        mgr = SessionManager(sessions_dir)
        s = await self._session(mgr, git_repo)
        wt, branch = Path(s.working_dir), s.branch
        (wt / "work.txt").write_text("uncommitted work\n")

        await mgr.stop(s.id)

        assert (wt / "work.txt").read_text() == "uncommitted work\n"
        assert worktree_for_branch(git_repo, branch) == wt
        assert not (git_repo / "work.txt").exists()

    @pytest.mark.asyncio
    async def test_stop_keeps_committed_work(self, home, sessions_dir, git_repo):
        mgr = SessionManager(sessions_dir)
        s = await self._session(mgr, git_repo)
        wt, branch = Path(s.working_dir), s.branch
        (wt / "work.txt").write_text("real work\n")
        _git(wt, "add", "work.txt")
        _git(wt, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "work")

        await mgr.stop(s.id)

        assert branch_exists(git_repo, branch)
        assert wt.exists()

    @pytest.mark.asyncio
    async def test_wastebin_delete_removes_the_worktree_and_branch(
        self, home, sessions_dir, git_repo,
    ):
        from agent_knots.storage import wastebin_store

        mgr = SessionManager(sessions_dir)
        s = await self._session(mgr, git_repo)
        wt, branch = Path(s.working_dir), s.branch
        (wt / "work.txt").write_text("discard me\n")
        await mgr.stop(s.id)
        assert wastebin_store().get(s.id).working_dir == str(wt)

        wastebin_store().delete(s.id)

        assert not wt.exists()
        assert not branch_exists(git_repo, branch)
        assert current_branch(git_repo) == "main"


class TestStart:
    @pytest.mark.asyncio
    async def test_start_runs_the_session_in_its_worktree(self, home, sessions_dir, git_repo):
        mgr = SessionManager(sessions_dir)
        session = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            working_dir=str(git_repo), runtime_override="inprocess",
        )
        assert session.branch == f"knots/{session.name}"
        assert session.branch_created and session.worktree_created
        assert is_linked_worktree(Path(session.working_dir))
        assert current_branch(Path(session.working_dir)) == session.branch
        assert current_branch(git_repo) == "main"
        assert mgr._repo_writers[session.working_dir] == session.id
        await mgr.stop(session.id)

    @pytest.mark.asyncio
    async def test_reviewer_gets_run_check_not_shell(self, home, sessions_dir, git_repo):
        """A reviewer shares the writer's tree: it can run the tests there
        through run_check, but has no shell or editor."""
        mgr = SessionManager(sessions_dir)
        writer = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            working_dir=str(git_repo), runtime_override="inprocess",
        )
        reviewer = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            working_dir=writer.working_dir, runtime_override="inprocess", advisory=True,
            allowed_tools=["read_task", "log_progress", "read_file", "run_check"],
        )
        names = set(reviewer._agent.tool_names)
        assert "run_check" in names and "read_file" in names
        assert "shell" not in names and "editor" not in names
        assert not mgr._writer_busy(writer.working_dir, reviewer.id)
        await mgr.stop(reviewer.id)
        await mgr.stop(writer.id)

    @pytest.mark.asyncio
    async def test_advisory_does_not_get_run_check_without_allowlist_permission(
        self, home, sessions_dir, git_repo,
    ):
        mgr = SessionManager(sessions_dir)
        writer = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            working_dir=str(git_repo), runtime_override="inprocess",
        )
        reviewer = await mgr.start(
            model="fake/model", api_key="fake-key", base_url="http://fake",
            working_dir=writer.working_dir, runtime_override="inprocess", advisory=True,
            allowed_tools=["read_task", "read_file"],
        )
        assert "run_check" not in reviewer._agent.tool_names
        await mgr.stop(reviewer.id)
        await mgr.stop(writer.id)


class TestSharedWorktreeDeletion:
    """Audit fix: every session on a task shares its worktree, so deleting
    one session's history entry must not remove work another still owns."""

    async def _task_sessions(self, mgr, git_repo, n=2):
        task = task_store().create(Task(id=new_task_id(), title="Shared work"))
        out = []
        for i in range(n):
            r = await mgr._ensure_branch(str(git_repo), None, task.id, f"s{i}", False)
            s = Session(id=f"s{i}", task_id=task.id, working_dir=r.worktree, branch=r.name,
                        branch_created=r.created, branch_base="main",
                        worktree_created=r.worktree_created)
            mgr._sessions[s.id] = s
            out.append(s)
            if i < n - 1:
                await mgr.stop(s.id)
        return out

    @pytest.mark.asyncio
    async def test_deleting_an_old_entry_keeps_a_live_sessions_worktree(
        self, home, sessions_dir, git_repo,
    ):
        from agent_knots.storage import wastebin_store

        mgr = SessionManager(sessions_dir)
        old, live = await self._task_sessions(mgr, git_repo)
        wt = Path(live.working_dir)
        (wt / "unreviewed.txt").write_text("live work\n")

        wastebin_store().delete(old.id, protected_branches={live.branch})

        assert (wt / "unreviewed.txt").read_text() == "live work\n"
        assert branch_exists(git_repo, live.branch)
        await mgr.stop(live.id)

    @pytest.mark.asyncio
    async def test_worktree_goes_only_with_its_last_entry(self, home, sessions_dir, git_repo):
        from agent_knots.storage import wastebin_store

        mgr = SessionManager(sessions_dir)
        a, b = await self._task_sessions(mgr, git_repo)
        wt = Path(b.working_dir)
        (wt / "unreviewed.txt").write_text("work\n")
        await mgr.stop(b.id)

        wastebin_store().delete(a.id)
        assert wt.exists(), "still referenced by b's entry"
        wastebin_store().delete(b.id)
        assert not wt.exists()
        assert not branch_exists(git_repo, b.branch)


class TestNeverInTheUsersCheckout:
    """Audit fix: a writer that can't get its own worktree or branch used
    to start anyway, in the user's own checkout."""

    @pytest.mark.asyncio
    async def test_same_titled_tasks_started_together_get_distinct_branches(
        self, home, sessions_dir, git_repo,
    ):
        import asyncio

        a = task_store().create(Task(id=new_task_id(), title="Fix login"))
        b = task_store().create(Task(id=new_task_id(), title="Fix login"))
        mgr = SessionManager(sessions_dir)

        ra, rb = await asyncio.gather(
            mgr._ensure_branch(str(git_repo), None, a.id, "s1", False),
            mgr._ensure_branch(str(git_repo), None, b.id, "s2", False),
        )

        assert {ra.name, rb.name} == {"knots/fix-login", "knots/fix-login-2"}
        assert ra.worktree and rb.worktree and ra.worktree != rb.worktree

    @pytest.mark.asyncio
    async def test_writer_without_isolation_is_refused(
        self, home, sessions_dir, git_repo, monkeypatch,
    ):
        from agent_knots.gitutil import BranchResult
        from agent_knots.session import manager as manager_mod

        async def no_worktree(*_a, **_k):
            return BranchResult(skipped_reason="worktree add failed: disk full")

        async def no_branch(*_a, **_k):
            return BranchResult(skipped_reason="checkout failed: busy")

        monkeypatch.setattr(manager_mod, "ensure_worktree_async", no_worktree)
        monkeypatch.setattr(manager_mod, "ensure_session_branch_async", no_branch)
        mgr = SessionManager(sessions_dir)

        with pytest.raises(RuntimeError, match="wasn't started in your checkout"):
            await mgr.start(
                model="fake/model", api_key="k", base_url="http://fake",
                working_dir=str(git_repo), runtime_override="inprocess",
            )
        assert mgr.active == []
        assert current_branch(git_repo) == "main"


class TestDeletedWorktreeFolder:
    @pytest.mark.asyncio
    async def test_a_hand_deleted_worktree_is_recreated(self, home, sessions_dir, git_repo):
        import shutil

        task = task_store().create(Task(id=new_task_id(), title="Come back later"))
        mgr = SessionManager(sessions_dir)
        first = await mgr._ensure_branch(str(git_repo), None, task.id, "s1", False)
        shutil.rmtree(first.worktree)  # the user cleared ~/.agent-knots/worktrees

        again = await mgr._ensure_branch(str(git_repo), None, task.id, "s2", False)

        assert again.skipped_reason is None
        assert again.name == first.name
        assert Path(again.worktree).is_dir()
        assert current_branch(Path(again.worktree)) == first.name
