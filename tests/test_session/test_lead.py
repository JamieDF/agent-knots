"""The lead (session/lead.py): one per workspace plus a global one,
restricted to coordinating, and resumable after a restart."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from agent_knots.config import db_path
from agent_knots.events import Event, EventType
from agent_knots.session.lead import LEAD_ALLOWED_TOOLS, get_or_start_lead, lead_prompt
from agent_knots.session.manager import SessionManager
from agent_knots.session.persist import DORMANT, get_session_row, recover_interrupted
from agent_knots.storage import reset_stores, session_recorder, wastebin_store
from agent_knots.storage.db import get_connection


@pytest.fixture
def sessions_dir():
    with tempfile.TemporaryDirectory() as d:
        yield Path(d)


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


def _repo(path: Path) -> Path:
    path.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.com"],
                 ["config", "user.name", "T"]):
        subprocess.run(["git", *args], cwd=path, check=True)
    (path / "README.md").write_text("line one\nline two\n")
    subprocess.run(["git", "add", "."], cwd=path, check=True)
    subprocess.run(["git", "commit", "-qm", "first commit"], cwd=path, check=True)
    return path


@pytest.fixture
def workspaces(tmp_path, home):
    from agent_knots.project.models import Project
    from agent_knots.storage import project_store

    a = _repo(tmp_path / "repo-a")
    b = _repo(tmp_path / "repo-b")
    project_store().create(Project(id="ws-a", name="A", repository=str(a)))
    project_store().create(Project(id="ws-b", name="B", repository=str(b)))
    return a, b


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def _fn(tool):
    return getattr(tool, "_tool_func", tool)


async def _stop_all(mgr):
    for s in list(mgr.active):
        await mgr.stop(s.id)


class TestLeadSession:
    @pytest.mark.asyncio
    async def test_lead_works_in_the_repo_without_branching_or_editing(
        self, home, sessions_dir, workspaces,
    ):
        repo_a, _ = workspaces
        mgr = SessionManager(sessions_dir)
        lead, how = await get_or_start_lead(mgr, "ws-a")

        assert how == "started"
        assert lead.role == "lead" and lead.name == "lead-ws-a"
        assert lead.working_dir == str(repo_a)
        assert lead.branch is None
        assert lead.allowed_tools == set(LEAD_ALLOWED_TOOLS)
        assert "shell_tool" not in lead.allowed_tools
        assert "editor_tool" not in lead.allowed_tools
        for name in ("spawn_agent", "read_file", "list_dir", "git_log", "list_workspaces"):
            assert name in lead._agent.tool_names
        await _stop_all(mgr)

    @pytest.mark.asyncio
    async def test_one_lead_per_scope(self, home, sessions_dir, workspaces):
        mgr = SessionManager(sessions_dir)
        a1, _ = await get_or_start_lead(mgr, "ws-a")
        a2, how = await get_or_start_lead(mgr, "ws-a")
        b, _ = await get_or_start_lead(mgr, "ws-b")
        g, _ = await get_or_start_lead(mgr, None)

        assert how == "running" and a1.id == a2.id
        assert len({a1.id, b.id, g.id}) == 3
        assert g.name == "lead" and g.project_id is None
        await _stop_all(mgr)

    @pytest.mark.asyncio
    async def test_concurrent_requests_start_one_lead(self, home, sessions_dir, workspaces):
        mgr = SessionManager(sessions_dir)
        results = await asyncio.gather(*(get_or_start_lead(mgr, "ws-a") for _ in range(5)))
        assert len({s.id for s, _ in results}) == 1
        await _stop_all(mgr)

    def test_global_prompt_says_to_ask_which_workspace(self):
        assert "list_workspaces" in lead_prompt(None)
        assert "list_workspaces" not in lead_prompt("ws-a")


class TestResume:
    @pytest.mark.asyncio
    async def test_lead_survives_a_restart_with_its_conversation(
        self, home, sessions_dir, workspaces,
    ):
        mgr = SessionManager(sessions_dir)
        lead, _ = await get_or_start_lead(mgr, "ws-a")
        lead_id, name = lead.id, lead.name
        convo = [
            {"role": "user", "content": [{"text": "We use SQLite for everything."}]},
            {"role": "assistant", "content": [{"text": "Noted."}]},
        ]
        lead._agent.messages[:] = convo
        lead._broadcast(Event(type=EventType.USER, session_id=lead_id, message="We use SQLite"))
        lead._broadcast(Event(type=EventType.MESSAGE, session_id=lead_id, message="Noted."))
        mgr._snapshot(lead)
        session_recorder().flush()

        # The process dies.
        conn = get_connection(db_path())
        raw = conn.execute("SELECT data FROM sessions WHERE id=?", (lead_id,)).fetchone()[0]
        data = json.loads(raw)
        data["pid"] = _dead_pid()
        conn.execute("UPDATE sessions SET data=? WHERE id=?", (json.dumps(data), lead_id))
        conn.commit()
        mgr._sessions.clear()
        reset_stores()

        assert recover_interrupted(db_path()) == [lead_id]
        assert get_session_row(db_path(), lead_id)["state"] == DORMANT
        assert wastebin_store().get(lead_id) is None  # not history, not ended

        mgr2 = SessionManager(sessions_dir)
        resumed, how = await get_or_start_lead(mgr2, "ws-a")

        assert how == "resumed"
        assert resumed.id == lead_id and resumed.name == name
        assert resumed._agent.messages == convo
        shown = [e.message for e in resumed._history]
        assert "We use SQLite" in shown and "Noted." in shown
        assert any("restarted" in m for m in shown)
        session_recorder().flush()
        assert get_session_row(db_path(), lead_id)["state"] == "live"
        # Resuming didn't duplicate the stored transcript.
        stored = get_connection(db_path()).execute(
            "SELECT COUNT(*) FROM session_events WHERE session_id=? AND type='message'", (lead_id,),
        ).fetchone()[0]
        assert stored == 1
        await _stop_all(mgr2)

    @pytest.mark.asyncio
    async def test_stopping_a_lead_means_the_next_one_starts_fresh(
        self, home, sessions_dir, workspaces,
    ):
        mgr = SessionManager(sessions_dir)
        first, _ = await get_or_start_lead(mgr, "ws-a")
        await mgr.stop(first.id)
        second, how = await get_or_start_lead(mgr, "ws-a")
        assert how == "started" and second.id != first.id
        await _stop_all(mgr)


class TestLeadTools:
    def _tools(self, wd):
        from agent_knots.session.lead import make_lead_tools

        return {t.tool_name: _fn(t) for t in make_lead_tools(str(wd))}

    def test_read_file_returns_numbered_lines(self, home, workspaces):
        repo_a, _ = workspaces
        out = self._tools(repo_a)["read_file"](path="README.md", start_line=2, max_lines=1)
        assert out["total_lines"] == 2
        assert out["content"].strip() == "2  line two"

    def test_read_file_refuses_paths_outside_the_workspace(self, home, workspaces):
        repo_a, _ = workspaces
        assert "error" in self._tools(repo_a)["read_file"](path="../repo-b/README.md")
        assert "error" in self._tools(repo_a)["read_file"](path="/etc/passwd")

    def test_list_dir_and_git_log(self, home, workspaces):
        repo_a, _ = workspaces
        tools = self._tools(repo_a)
        assert tools["list_dir"]()["entries"] == ["README.md"]
        assert tools["git_log"]()["commits"][0].endswith("first commit")

    def test_git_diff_shows_branch_and_uncommitted_changes(self, home, workspaces):
        import subprocess

        repo_a, _ = workspaces

        def git(*a):
            subprocess.run(["git", *a], cwd=repo_a, check=True, capture_output=True)

        base = subprocess.run(["git", "branch", "--show-current"], cwd=repo_a,
                              capture_output=True, text=True).stdout.strip()
        git("checkout", "-q", "-b", "feature")
        (repo_a / "new.py").write_text("x = 1\n")
        git("add", "new.py")
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "add new")
        (repo_a / "README.md").write_text("changed\n")
        diff = self._tools(repo_a)["git_diff"]
        out = diff(base=base)
        assert "new.py" in out["diff"] and "+changed" in out["diff"]
        assert "new.py" not in diff(base=base, path="README.md")["diff"]
        assert "README.md" in diff(base=base, stat_only=True)["diff"]
        assert "error" in diff(base="nope")
        assert "error" in diff(base=base, path="../x")

    def test_git_tools_refuse_options_as_branch_names(self, home, workspaces, tmp_path):
        """git log --output=<file> writes anywhere: a branch name must never
        be read as an option."""
        repo_a, _ = workspaces
        target = tmp_path / "written"
        tools = self._tools(repo_a)
        assert "error" in tools["git_log"](branch=f"--output={target}")
        assert "error" in tools["git_diff"](base=f"--output={target}")
        assert not target.exists()
        assert "error" in tools["git_log"](branch="no-such-branch")

    def test_list_workspaces(self, home, workspaces):
        out = self._tools(workspaces[0])["list_workspaces"]()
        assert {w["id"] for w in out["workspaces"]} == {"ws-a", "ws-b"}


def _invoke(tool, **args):
    """Call a tool the way Strands does for a model's tool call, with an
    Agent in the invocation state: a parameter named `agent` would get the
    Agent itself, not what the model sent."""

    async def run():
        out = None
        use = {"toolUseId": "t1", "name": tool.tool_name, "input": args}
        async for event in tool.stream(use, {"agent": object()}):
            out = event
        return out

    result = asyncio.run(run())["tool_result"]
    assert result["status"] == "success", result
    return json.loads(result["content"][0]["text"])


class TestLeadSeesWorkerCopies:
    """The workspace folder only holds committed work: the lead's read tools
    take `agent_id` to look at one of its agents' own working copy."""

    def _tools(self, wd, worktree_of):
        from agent_knots.session.lead import make_lead_tools

        tools = {t.tool_name: t for t in make_lead_tools(str(wd), worktree_of)}
        return {name: (lambda t: lambda **a: _invoke(t, **a))(t) for name, t in tools.items()}

    def test_agent_id_reads_that_agents_copy_uncommitted_edits_included(
        self, home, workspaces, tmp_path,
    ):
        repo_a, _ = workspaces
        worker = tmp_path / "worker-copy"
        subprocess.run(["git", "worktree", "add", "-q", "-b", "agent/w", str(worker)],
                       cwd=repo_a, check=True)
        (worker / "README.md").write_text("line one\nworker edit\n")
        (worker / "brand_new.py").write_text("y = 2\n")

        def worktree_of(agent):
            return str(worker) if agent == "w" else {"error": f"no agent {agent!r} of yours"}

        tools = self._tools(repo_a, worktree_of)
        assert "worker edit" not in tools["read_file"](path="README.md")["content"]
        assert "worker edit" in tools["read_file"](path="README.md", agent_id="w")["content"]
        assert "brand_new.py" in tools["list_dir"](agent_id="w")["entries"]
        assert tools["git_log"](agent_id="w")["commits"][0].endswith("first commit")
        assert tools["git_diff"](base="main")["diff"] == "(no changes)"
        diff = tools["git_diff"](base="main", agent_id="w")["diff"]
        assert "+worker edit" in diff and "+y = 2" in diff
        stat = tools["git_diff"](base="main", stat_only=True, agent_id="w")["diff"]
        assert "brand_new.py" in stat
        assert "brand_new.py" not in tools["git_diff"](
            base="main", path="README.md", agent_id="w")["diff"]
        assert "error" in tools["read_file"](path="../README.md", agent_id="w")
        assert "error" in tools["read_file"](path="README.md", agent_id="someone-else")

    def test_the_model_can_set_agent_id(self, home, workspaces):
        """Every argument the lead's read tools take must be in the schema
        the model sees: Strands drops `agent` from it, for one."""
        import inspect

        from agent_knots.session.lead import make_lead_tools, make_repo_read_tools

        lead = make_lead_tools(str(workspaces[0]), lambda a: {"error": "x"})
        repo_read_names = {"read_file", "list_dir", "git_log", "git_diff"}
        for t in lead:
            shown = set(t.tool_spec["inputSchema"]["json"]["properties"])
            assert set(inspect.signature(_fn(t)).parameters) == shown, t.tool_name
            if t.tool_name in repo_read_names:
                assert "agent_id" in shown, t.tool_name
        for t in make_repo_read_tools(str(workspaces[0])):
            assert "agent_id" not in t.tool_spec["inputSchema"]["json"]["properties"]

    @pytest.mark.asyncio
    async def test_lead_finds_only_its_own_agents_copies(self, home, sessions_dir, workspaces):
        from agent_knots.session.lead import child_worktree
        from agent_knots.session.subagents import make_subagent_tools

        mgr = SessionManager(sessions_dir)
        lead, _ = await get_or_start_lead(mgr, "ws-a")
        other, _ = await get_or_start_lead(mgr, "ws-b")
        spawn = {t.tool_name: _fn(t) for t in make_subagent_tools(mgr, lead.id)}["spawn_agent"]
        info = await asyncio.to_thread(spawn, title="Edit readme", instructions="i")
        child = mgr.get(info["agent_id"])
        wd, name = child.working_dir, child.name

        assert child_worktree(mgr, lead.id, child.id) == wd
        assert child_worktree(mgr, lead.id, name) == wd
        assert "error" in child_worktree(mgr, other.id, child.id)
        assert "error" in child_worktree(mgr, lead.id, "nobody")

        # Once it has ended, its folder (kept for its unmerged work) is
        # still found, from the sessions table.
        (Path(wd) / "work.txt").write_text("unfinished\n")
        await mgr.stop(child.id)
        session_recorder().flush()
        assert child not in mgr.active
        assert Path(wd).is_dir()
        assert child_worktree(mgr, lead.id, child.id) == wd
        assert child_worktree(mgr, lead.id, name) == wd
        assert "error" in child_worktree(mgr, other.id, child.id)
        await _stop_all(mgr)


class TestGlobalLeadRouting:
    @pytest.mark.asyncio
    async def test_global_lead_sends_work_to_the_named_workspace(
        self, home, sessions_dir, workspaces,
    ):
        from agent_knots.session.subagents import make_subagent_tools

        mgr = SessionManager(sessions_dir)
        lead, _ = await get_or_start_lead(mgr, None)
        spawn = {t.tool_name: _fn(t) for t in make_subagent_tools(mgr, lead.id)}["spawn_agent"]

        info = await asyncio.to_thread(spawn, title="Dark mode", instructions="i", workspace="ws-b")
        assert mgr.get(info["agent_id"]).project_id == "ws-b"
        bad = await asyncio.to_thread(spawn, title="x", instructions="i", workspace="nope")
        assert "error" in bad
        await _stop_all(mgr)

    @pytest.mark.asyncio
    async def test_workspace_lead_cannot_send_work_elsewhere(self, home, sessions_dir, workspaces):
        from agent_knots.session.subagents import make_subagent_tools

        mgr = SessionManager(sessions_dir)
        lead, _ = await get_or_start_lead(mgr, "ws-a")
        spawn = {t.tool_name: _fn(t) for t in make_subagent_tools(mgr, lead.id)}["spawn_agent"]
        out = await asyncio.to_thread(spawn, title="x", instructions="i", workspace="ws-b")
        assert "error" in out
        await _stop_all(mgr)


class TestLeadApi:
    @pytest.mark.asyncio
    async def test_open_and_list_leads(self, home, sessions_dir, workspaces):
        from agent_knots.cockpit.web.auth import load_or_create_token
        from agent_knots.cockpit.web.server import create_app
        from agent_knots.config import cockpit_token_file

        token = load_or_create_token(cockpit_token_file())
        mgr = SessionManager(sessions_dir)
        app = create_app(mgr)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            c.cookies.set("agent-knots-session", token)
            first = await c.post("/api/lead", json={"project_id": "ws-a"})
            assert first.status_code == 200
            assert first.json()["status"] == "started"
            assert first.json()["lead"]["role"] == "lead"
            again = await c.post("/api/lead", json={"project_id": "ws-a"})
            assert again.json()["status"] == "running"
            assert again.json()["lead"]["id"] == first.json()["lead"]["id"]
            glob = await c.post("/api/lead", json={})
            assert glob.json()["lead"]["project_id"] is None
            assert (await c.post("/api/lead", json={"project_id": "nope"})).status_code == 404

            session_recorder().flush()
            leads = (await c.get("/api/leads")).json()["leads"]
            assert {(lead["project_id"], lead["state"]) for lead in leads} == {
                ("ws-a", "running"), (None, "running"),
            }
            peek = (await c.get("/api/lead?project=ws-b")).json()
            assert peek["lead"] is None
        await _stop_all(mgr)

    @pytest.mark.asyncio
    async def test_open_lead_ignores_mistral_retention(self, home, sessions_dir, monkeypatch):
        from agent_knots import runs
        from agent_knots.cockpit.web.auth import load_or_create_token
        from agent_knots.cockpit.web.server import create_app
        from agent_knots.config import cockpit_token_file

        monkeypatch.setenv("AGENT_KNOTS_API_KEY", "sk-fake")
        monkeypatch.setenv("AGENT_KNOTS_MODEL", "mistral-5-0-nano")
        monkeypatch.setenv("AGENT_KNOTS_BASE_URL", "https://api.mistral.ai/v1")
        monkeypatch.setattr(runs, "context_tokens", lambda *a, **k: (32768, "test"))
        runs.save(runs.from_dict({"prompt_cache": True, "prompt_cache_retention": "24h"}))
        token = load_or_create_token(cockpit_token_file())
        mgr = SessionManager(sessions_dir)
        app = create_app(mgr)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            c.cookies.set("agent-knots-session", token)
            response = await c.post("/api/lead", json={})

        assert response.status_code == 200
        lead = response.json()["lead"]
        assert lead["model"] == "mistral-5-0-nano"
        cache = mgr.get(lead["id"])._agent.model.config["cache_config"]
        assert cache.cache_key == f"agent-knots-{lead['id']}"
        assert cache.ttl is None
        await _stop_all(mgr)


class TestLeadMessages:
    @pytest.mark.asyncio
    async def test_messages_to_a_busy_lead_queue_as_the_user(self, home, sessions_dir, workspaces):
        from agent_knots.cockpit.web.auth import load_or_create_token
        from agent_knots.cockpit.web.server import create_app
        from agent_knots.config import cockpit_token_file

        token = load_or_create_token(cockpit_token_file())
        mgr = SessionManager(sessions_dir)
        lead, _ = await get_or_start_lead(mgr, "ws-a")
        busy = asyncio.get_running_loop().create_future()
        lead._task = asyncio.ensure_future(busy)
        app = create_app(mgr)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            c.cookies.set("agent-knots-session", token)
            resp = await c.post(f"/api/lead/{lead.id}/message", json={"message": "also do X"})
            assert resp.json() == {"status": "queued"}
            blank = await c.post(f"/api/lead/{lead.id}/message", json={"message": " "})
            assert blank.status_code == 400
            missing = await c.post("/api/lead/nope/message", json={"message": "hi"})
            assert missing.status_code == 404
        assert lead._inbox == [("also do X", "user")]

        sent = []

        async def fake_send(session_id, message, *, source="user", reserved=False):
            sent.append((message, source))

        mgr.send = fake_send
        busy.set_result(None)
        await asyncio.sleep(0)
        mgr._after_turn(lead)
        await asyncio.sleep(0.05)
        assert sent == [("also do X", "user")]
        await _stop_all(mgr)

    @pytest.mark.asyncio
    async def test_agent_response_carries_parent_id(self, home, sessions_dir, workspaces):
        from agent_knots.cockpit.web.routes.agents import _agent_to_response
        from agent_knots.session.subagents import make_subagent_tools

        mgr = SessionManager(sessions_dir)
        lead, _ = await get_or_start_lead(mgr, "ws-a")
        spawn = {t.tool_name: _fn(t) for t in make_subagent_tools(mgr, lead.id)}["spawn_agent"]
        info = await asyncio.to_thread(spawn, title="t", instructions="i")
        child = mgr.get(info["agent_id"])
        child.stop_reason = "limit_turns"
        child.request_usage = {"turns": 1, "total_tokens": 20}
        response = _agent_to_response(child)
        assert response["parent_id"] == lead.id
        assert response["stop_reason"] == "limit_turns"
        assert response["request_usage"] == {"turns": 1, "total_tokens": 20}
        assert _agent_to_response(lead)["parent_id"] is None
        await _stop_all(mgr)


class TestPlanApproval:
    """The lead's propose_plan: a plan card the user approves per task."""

    TASKS = [
        {"title": "Add endpoint", "instructions": "GET /health", "acceptance_criteria": ["returns 200"]},
        {"title": "Write docs", "instructions": "", "acceptance_criteria": []},
    ]

    def test_interpreting_answers(self):
        from agent_knots.session.features import interpret_plan_answer

        start = interpret_plan_answer(json.dumps({"decision": "start", "approved": [1]}), self.TASKS)
        assert start["decision"] == "start"
        assert [t["title"] for t in start["approved"]] == ["Write docs"]
        assert start["skipped"] == ["Add endpoint"]
        # Typed text is a request for changes, as is approving nothing.
        assert interpret_plan_answer("make it smaller", self.TASKS) == {
            "decision": "changes", "approved": [], "skipped": ["Add endpoint", "Write docs"],
            "note": "make it smaller",
        }
        assert interpret_plan_answer(json.dumps({"decision": "start", "approved": []}), self.TASKS)["decision"] == "changes"
        # The card can pick a provider per task; it rides along on the task.
        picked = interpret_plan_answer(json.dumps({
            "decision": "start", "approved": [0, 1], "providers": {"1": "secondary"},
        }), self.TASKS)
        assert "provider" not in picked["approved"][0]
        assert picked["approved"][1]["provider"] == "secondary"

    @pytest.mark.asyncio
    async def test_the_lead_waits_on_the_plan_card_and_gets_the_decision(self, home, sessions_dir, workspaces):
        from agent_knots.cockpit.web.auth import load_or_create_token
        from agent_knots.cockpit.web.server import create_app
        from agent_knots.config import cockpit_token_file

        mgr = SessionManager(sessions_dir)
        lead, _ = await get_or_start_lead(mgr, "ws-a")
        assert "propose_plan" in lead._agent.tool_names and "propose_plan" in lead.allowed_tools
        propose = _fn(lead._agent.tool_registry.registry["propose_plan"])

        waiting = asyncio.create_task(asyncio.to_thread(propose, summary="Health check", tasks=self.TASKS))
        token = load_or_create_token(cockpit_token_file())
        async with AsyncClient(transport=ASGITransport(app=create_app(mgr)), base_url="http://test") as c:
            c.cookies.set("agent-knots-session", token)
            for _ in range(100):
                pq = (await c.get(f"/api/agent/{lead.id}")).json()["pending_question"]
                if pq:
                    break
                await asyncio.sleep(0.02)
            assert pq["plan"]["summary"] == "Health check"
            assert [t["title"] for t in pq["plan"]["tasks"]] == ["Add endpoint", "Write docs"]
            await c.post(f"/api/agent/{lead.id}/answer",
                         data={"answer": json.dumps({"decision": "create_only", "approved": [0], "note": ""})})
        result = await asyncio.wait_for(waiting, 2)
        assert result["decision"] == "create_only"
        assert [t["title"] for t in result["approved"]] == ["Add endpoint"]
        assert lead._pending_question is None
        await _stop_all(mgr)


class TestLeadSessionSwitching:
    @pytest.mark.asyncio
    async def test_new_lead_shelves_previous_and_resume_switches_back(
        self, home, sessions_dir, workspaces,
    ):
        from agent_knots.cockpit.web.auth import load_or_create_token
        from agent_knots.cockpit.web.server import create_app
        from agent_knots.config import cockpit_token_file

        token = load_or_create_token(cockpit_token_file())
        mgr = SessionManager(sessions_dir)
        app = create_app(mgr)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            c.cookies.set("agent-knots-session", token)

            # 1. Start first lead in ws-a and give it a real conversation.
            first_resp = await c.post("/api/lead", json={"project_id": "ws-a"})
            assert first_resp.status_code == 200
            first_id = first_resp.json()["lead"]["id"]
            first_sess = mgr.get(first_id)
            first_convo = [
                {"role": "user", "content": [{"text": "First chat topic"}]},
                {"role": "assistant", "content": [{"text": "First reply"}]},
            ]
            first_sess._agent.messages[:] = first_convo
            first_sess._broadcast(Event(type=EventType.USER, session_id=first_id, message="First chat topic"))
            first_sess._broadcast(Event(type=EventType.MESSAGE, session_id=first_id, message="First reply"))
            mgr._snapshot(first_sess)
            session_recorder().flush()

            # Also open a global lead so we can verify scope filtering.
            global_resp = await c.post("/api/lead", json={})
            global_id = global_resp.json()["lead"]["id"]

            # 2. Start a new lead in ws-a — shelves first_id as DORMANT.
            second_resp = await c.post("/api/lead/new", json={"project_id": "ws-a"})
            assert second_resp.status_code == 200
            assert second_resp.json()["status"] == "started"
            second_id = second_resp.json()["lead"]["id"]
            assert second_id != first_id
            assert get_session_row(db_path(), first_id)["state"] == DORMANT
            assert wastebin_store().get(first_id) is None

            second_sess = mgr.get(second_id)
            second_convo = [
                {"role": "user", "content": [{"text": "Second chat topic"}]},
                {"role": "assistant", "content": [{"text": "Second reply"}]},
            ]
            second_sess._agent.messages[:] = second_convo
            second_sess._broadcast(Event(type=EventType.USER, session_id=second_id, message="Second chat topic"))
            second_sess._broadcast(Event(type=EventType.MESSAGE, session_id=second_id, message="Second reply"))
            mgr._snapshot(second_sess)
            session_recorder().flush()

            # 3. List sessions for ws-a: both present with titles; global excluded.
            listed = (await c.get("/api/leads/sessions?project=ws-a")).json()["sessions"]
            by_id = {s["id"]: s for s in listed}
            assert set(by_id) == {first_id, second_id}
            assert global_id not in by_id
            assert by_id[first_id]["title"] == "First chat topic"
            assert by_id[first_id]["state"] == DORMANT
            assert by_id[first_id]["message_count"] == 2
            assert by_id[second_id]["title"] == "Second chat topic"
            assert by_id[second_id]["state"] == "running"

            # 4. Switch back & resume first_id directly.
            resumed_resp = await c.post(f"/api/lead/{first_id}/resume")
            assert resumed_resp.status_code == 200
            assert resumed_resp.json()["status"] == "resumed"
            assert resumed_resp.json()["lead"]["id"] == first_id
            assert get_session_row(db_path(), second_id)["state"] == DORMANT

            resumed_sess = mgr.get(first_id)
            assert resumed_sess._agent.messages == first_convo
            assert any(e.message == "First chat topic" for e in resumed_sess._history)

            # 5. Delete the shelved second conversation.
            del_resp = await c.delete(f"/api/lead/{second_id}")
            assert del_resp.status_code == 200
            listed_after = (await c.get("/api/leads/sessions?project=ws-a")).json()["sessions"]
            assert [s["id"] for s in listed_after] == [first_id]
            assert (await c.delete("/api/lead/nope")).status_code == 404
            assert (await c.post("/api/lead/nope/resume")).status_code == 404

        await _stop_all(mgr)

    @pytest.mark.asyncio
    async def test_new_lead_discards_blank_session_and_resumes_stopped_lead(
        self, home, sessions_dir, workspaces,
    ):
        from agent_knots.cockpit.web.auth import load_or_create_token
        from agent_knots.cockpit.web.server import create_app
        from agent_knots.config import cockpit_token_file

        token = load_or_create_token(cockpit_token_file())
        mgr = SessionManager(sessions_dir)
        app = create_app(mgr)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            c.cookies.set("agent-knots-session", token)

            # Blank lead discarded when clicking + New chat
            blank_id = (await c.post("/api/lead", json={"project_id": "ws-a"})).json()["lead"]["id"]
            fresh_id = (await c.post("/api/lead/new", json={"project_id": "ws-a"})).json()["lead"]["id"]
            assert fresh_id != blank_id
            listed = (await c.get("/api/leads/sessions?project=ws-a")).json()["sessions"]
            assert [s["id"] for s in listed] == [fresh_id]

            # A previously stopped (ended) lead can still be resumed cleanly
            sess = mgr.get(fresh_id)
            convo = [
                {"role": "user", "content": [{"text": "Stopped earlier"}]},
                {"role": "assistant", "content": [{"text": "Still here"}]},
            ]
            sess._agent.messages[:] = convo
            sess._broadcast(Event(type=EventType.USER, session_id=fresh_id, message="Stopped earlier"))
            sess._broadcast(Event(type=EventType.MESSAGE, session_id=fresh_id, message="Still here"))
            mgr._snapshot(sess)
            await mgr.stop(fresh_id)
            assert wastebin_store().get(fresh_id) is not None

            resumed = await c.post(f"/api/lead/{fresh_id}/resume")
            assert resumed.status_code == 200
            assert resumed.json()["status"] == "resumed"
            assert wastebin_store().get(fresh_id) is None
            live = mgr.get(fresh_id)
            assert live._agent.messages == convo
            assert all(e.type != EventType.ENDED for e in live._history)

        await _stop_all(mgr)
