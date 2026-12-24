"""Subagents: a session spawning, supervising and hearing back from others.

Replaces the old fire-and-forget ``delegate_task``, which started the
child with no workspace (so it ran in an empty folder instead of the
parent's repo), recorded no parent/child link, and told the parent to
poll ``read_task`` with no signal that anything had finished.

A parent session gets five tools:

- ``spawn_agent``: create a sub-task in the parent's workspace and start
  an agent on it. In a git workspace the child gets its own branch and
  worktree (via its task). Returns immediately, or waits for the result.
- ``list_agents`` / ``check_agent``: what its children are doing.
- ``message_agent``: send a child a message, or answer its question.
- ``stop_agent``: end a child.

When a child finishes a turn, SessionManager posts a structured result
into the parent's conversation (see build_result / format_result), so
the parent never polls. When a child asks a question, the parent hears
about it first and can answer it or ask the user.

Children don't get these tools themselves: one level of spawning keeps
fan-out bounded and the tree readable.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import time
from pathlib import Path
from typing import Any

from strands.tools import tool as _tool_dec
from strands.types.tools import ToolContext

from agent_knots.events import Event, EventType

MAX_LIVE_CHILDREN = 4
_START_TIMEOUT = 60.0
_FINAL_TEXT_LIMIT = 2000


# ── results ──────────────────────────────────────────────────────────────


def final_text(session: Any) -> str:
    """The agent's reply in its most recent turn: the streamed MESSAGE
    deltas since the last "Agent started." marker, joined."""
    parts: list[str] = []
    for event in reversed(session._history):
        if event.type == EventType.STATE_CHANGE and event.message == "Agent started.":
            break
        if event.type == EventType.MESSAGE and event.message:
            parts.append(event.message)
    return "".join(reversed(parts)).strip()


def child_state(session: Any) -> str:
    """running / waiting (asked a question) / error / idle."""
    pending = session._pending_question
    if pending and pending.get("event") and not pending["event"].is_set():
        return "waiting"
    if session.running:
        return "running"
    if session.stop_reason.startswith("limit_"):
        return "limit"
    if session._last_error:
        return "error"
    return "idle"


def build_result(session: Any) -> dict[str, Any]:
    """A structured summary of where a child agent has got to."""
    result: dict[str, Any] = {
        "agent_id": session.id,
        "name": session.name,
        "state": child_state(session),
        "task_id": session.task_id,
        "branch": session.branch,
        "tokens": session.tokens_used,
        "stop_reason": session.stop_reason,
        "final_message": final_text(session),
    }
    if session._last_error:
        result["error"] = session._last_error

    if session.task_id:
        try:
            from agent_knots.storage import task_store

            task = task_store().get(session.task_id)
            if task is not None:
                result["title"] = task.title
                result["task_status"] = task.status.value
                result["criteria_met"] = len(task.criteria_met)
                result["criteria_total"] = len(task.acceptance_criteria)
                # Moving a task to review pauses the agent mid-turn, often
                # before it writes a reply; its last progress entry is
                # then the best summary of what it did.
                if not result["final_message"] and task.progress:
                    last = task.progress[-1]
                    note = last.entry
                    if last.actions_taken:
                        note += "\nActions: " + "; ".join(last.actions_taken)
                    result["final_message"] = f"(from its progress log) {note}".strip()
        except Exception:
            pass

    if session.working_dir:
        try:
            from agent_knots.gitutil import _git_diff_stat, commits_ahead, is_repo

            wd = Path(session.working_dir)
            if is_repo(wd):
                files = _git_diff_stat(wd)
                result["files_changed"] = [f["path"] for f in files]
                result["lines_added"] = sum(f["added"] for f in files)
                result["lines_deleted"] = sum(f["deleted"] for f in files)
                if session.branch and session.branch_base:
                    ahead = commits_ahead(wd, session.branch, session.branch_base)
                    result["commits"] = max(ahead, 0)
        except Exception:
            pass
    return result


_STATE_WORDS = {
    "idle": "finished, waiting for instructions",
    "running": "still running",
    "waiting": "waiting on a question",
    "error": "stopped on an error",
    "limit": "stopped at a run limit",
}


def format_result(result: dict[str, Any], *, headline: str = "finished its turn") -> str:
    """The message posted into the parent's conversation."""
    title = result.get("title") or "its task"
    if result.get("state") == "limit" and headline == "finished its turn":
        headline = "stopped at a run limit"
    lines = [f'[subagent result] {result["name"]} {headline} on "{title}".']
    facts = [f"state: {_STATE_WORDS.get(result['state'], result['state'])}"]
    if "task_status" in result:
        facts.append(f"task: {result['task_status']}")
    if result.get("criteria_total"):
        facts.append(f"criteria: {result['criteria_met']}/{result['criteria_total']} met")
    if "files_changed" in result:
        n = len(result["files_changed"])
        added, deleted = result.get("lines_added", 0), result.get("lines_deleted", 0)
        facts.append(f"files: {n} changed (+{added} −{deleted})")
    if result.get("commits"):
        facts.append(f"commits: {result['commits']}")
    if result.get("branch"):
        facts.append(f"branch: {result['branch']}")
    lines.append(" | ".join(facts))
    if result.get("error"):
        lines.append(f"Error: {result['error']}")
    text = result.get("final_message") or "(no reply text)"
    if len(text) > _FINAL_TEXT_LIMIT:
        text = text[:_FINAL_TEXT_LIMIT] + " …(truncated; use check_agent for more)"
    lines.append("Its reply:")
    lines.append(text)
    lines.append(
        f'(agent_id "{result["agent_id"]}": use check_agent, message_agent or stop_agent.)',
    )
    return "\n".join(lines)


def format_question(child: Any, question: str, options: list[str] | None) -> str:
    opts = f" Options: {', '.join(options)}." if options else ""
    return (
        f'[subagent question] {child.name} (agent_id "{child.id}") is waiting on: '
        f"{question}{opts}\n"
        "Answer it with message_agent if you can; ask the user (ask_user) if it's "
        "their decision."
    )


# ── tools ────────────────────────────────────────────────────────────────


# ── briefs ───────────────────────────────────────────────────────────────

# The user's own words are passed on up to this length.
_USER_REQUEST_LIMIT = 3000


def latest_user_message(parent: Any) -> str:
    """The last thing the user said to the parent (not a subagent report),
    so a worker sees the request in the user's own words."""
    for event in reversed(getattr(parent, "_history", []) or []):
        if getattr(event, "type", None) != EventType.USER:
            continue
        if (getattr(event, "data", None) or {}).get("source"):
            continue  # a subagent result or question, not the user
        text = (getattr(event, "message", "") or "").strip()
        if text:
            return text
    return ""


def compose_brief(instructions: str, *, findings: str = "", rules: str = "",
                  verify: str = "", user_request: str = "") -> str:
    """The brief a worker starts from, and its task's description.

    Leads that pass on only a goal leave workers to rediscover what the
    lead already read, and to break rules they were never told (the
    HarnessTax study saw rules passed on in only 24% of hand-offs, and
    the workers that weren't told broke them). So the brief has room for
    each, and always carries the user's latest request word for word.
    The acceptance criteria come with the task context separately."""
    parts = [f"## Goal\n{instructions.strip()}"]
    if findings.strip():
        parts.append(f"## What the lead already found\n{findings.strip()}")
    if rules.strip():
        parts.append(f"## Rules for this work\n{rules.strip()}")
    if verify.strip():
        parts.append(f"## How to check it\n{verify.strip()}")
    if user_request:
        quoted = user_request[:_USER_REQUEST_LIMIT]
        if len(user_request) > _USER_REQUEST_LIMIT:
            quoted += " [...]"
        quoted = "\n".join(f"> {line}" for line in quoted.splitlines())
        parts.append(f"## The user's request to the lead, word for word\n{quoted}")
    parts.append(
        "Keep going until every acceptance criterion is met and you have checked it "
        "(run the tests or the build). Don't stop at a plan or a partial change. If "
        "something blocks you, say what with ask_user."
    )
    return "\n\n".join(parts)


def make_subagent_tools(session_manager: Any, parent_id: str) -> list[Any]:
    """The five supervision tools for one parent session.

    Must be called from the parent's own start() (a coroutine), so the
    running loop can be captured here: Strands runs synchronous tools in
    a worker thread with no loop of its own, and anything they schedule
    has to go through run_coroutine_threadsafe onto this one.
    """
    loop = asyncio.get_running_loop()

    def _run(
        coro: Any, timeout: float = _START_TIMEOUT, *, cancel_on_timeout: bool = True,
    ) -> Any:
        fut = asyncio.run_coroutine_threadsafe(coro, loop)
        try:
            return fut.result(timeout)
        except concurrent.futures.TimeoutError:
            # Otherwise the coroutine keeps running on the loop after the
            # tool has given up on it (e.g. a wait loop polling forever).
            if cancel_on_timeout:
                fut.cancel()
            raise

    def _child(agent_id: str) -> Any:
        child = session_manager.get(agent_id)
        if child is None or child.parent_id != parent_id:
            return None
        return child

    @_tool_dec(description=(
        "Start another agent on a piece of work, in your workspace. It gets its own task "
        "and (in a git repo) its own branch, so it can't disturb your files. By default "
        "this returns immediately and the agent's result is posted to you when it "
        "finishes; set wait=true to block until it does."
    ), context=True)
    def spawn_agent(
        title: str,
        instructions: str,
        acceptance_criteria: list[str] | None = None,
        findings: str = "",
        rules: str = "",
        verify: str = "",
        wait: bool = False,
        wait_minutes: float = 10.0,
        workspace: str = "",
        provider: str = "",
        tool_context: ToolContext | None = None,
    ) -> dict:
        """Start a subagent. It doesn't see your conversation: the brief
        you give here is all it knows besides the repo and the standing
        instructions every agent gets.

        Args:
            title: Short name for the work, used for its task and branch.
            instructions: The goal: what to change and why.
            acceptance_criteria: Verifiable conditions for "done".
            findings: What you already know that it would otherwise have to
                find again: relevant file paths, function names, line numbers,
                how things fit together, what you ruled out. Be specific.
            rules: Every constraint the user gave for this work in your
                conversation (what not to touch, style, scope, libraries),
                restated in full.
            verify: How to check the work: the exact test or build commands,
                and what passing looks like.
            wait: Block until it finishes its first turn and return its result.
            wait_minutes: Upper bound on waiting when wait is true.
            workspace: Which workspace (id) the work belongs to. Only for a
                lead with no workspace of its own (the global lead).
            provider: Which model provider runs it, by name. Leave empty for
                the usual one; pass the task's "provider" from an approved plan.

        Returns:
            The new agent's id, name, task and branch (and its result if wait is true).
        """
        parent = session_manager.get(parent_id)
        if parent is None:
            return {"error": "your session is no longer running"}
        live = [s for s in session_manager.active if s.parent_id == parent_id]
        if len(live) >= MAX_LIVE_CHILDREN:
            return {"error": (
                f"you already have {len(live)} subagents running "
                f"(max {MAX_LIVE_CHILDREN}); stop or wait for one first"
            )}

        from agent_knots.storage import project_store, task_store
        from agent_knots.task.models import Task, TaskStatus, new_task_id

        project_id = parent.project_id
        if workspace and workspace != (parent.project_id or ""):
            if parent.project_id:
                return {"error": (
                    f"you work in workspace {parent.project_id!r}; "
                    "only the global lead picks a workspace"
                )}
            if project_store().get(workspace) is None:
                return {"error": f"no workspace {workspace!r} (see list_workspaces)"}
            project_id = workspace

        brief = compose_brief(
            instructions, findings=findings, rules=rules, verify=verify,
            user_request=latest_user_message(parent),
        )
        task = task_store().create(Task(
            id=new_task_id(),
            title=title,
            description=brief,
            acceptance_criteria=list(acceptance_criteria or []),
            status=TaskStatus.IN_PROGRESS,
            project=project_id or "",
            created_by="lead" if parent.role == "lead" else f"agent:{parent.name}",
        ))

        try:
            # Not cancelled on timeout: a half-finished start could leave a
            # worktree or session behind. It carries on and registers.
            child = _run(session_manager.start(
                mode="agent",
                task_id=task.id,
                task_description=brief,
                project_id=project_id,
                # A workspace resolves to its repo (and a worktree per
                # task); without one, share the parent's folder.
                working_dir=None if project_id else parent.working_dir,
                parent_id=parent_id,
                provider=provider,
                invocation_context=(
                    tool_context.invocation_context if tool_context is not None else None
                ),
            ), cancel_on_timeout=False)
        except concurrent.futures.TimeoutError:
            return {
                "status": "starting",
                "task_id": task.id,
                "message": (
                    "It's taking a while to start (setting up its branch). It will show up "
                    "in list_agents and report back as usual. Don't spawn it again."
                ),
            }
        except Exception as exc:
            return {"error": f"could not start the agent: {exc}", "task_id": task.id}

        parent._broadcast(Event(
            type=EventType.DELEGATE,
            session_id=parent_id,
            message=title,
            data={
                "sub_session_id": child.id,
                "sub_task_id": task.id,
                "title": title,
                "name": child.name,
                "branch": child.branch,
            },
        ))

        info = {
            "agent_id": child.id,
            "name": child.name,
            "task_id": task.id,
            "branch": child.branch,
        }
        if not wait:
            info["status"] = "started"
            info["message"] = "Started. Its result will be posted to you when it finishes."
            return info

        # Waiting: take this result ourselves rather than also having it
        # posted into the conversation afterwards.
        child._report_to_parent = False
        try:
            _run(_wait_for_turn(child), timeout=max(wait_minutes, 0.01) * 60)
        except Exception:
            child._report_to_parent = True
            info["status"] = "still running"
            info["message"] = "Stopped waiting; its result will be posted to you when it finishes."
            return info
        child._report_to_parent = True
        result = build_result(child)
        pending = child._pending_question
        if pending and not pending["event"].is_set():
            result["question"] = pending.get("question")
            result["options"] = pending.get("options")
            info["status"] = "waiting on a question"
        else:
            info["status"] = "finished"
        info["result"] = result
        return info

    @_tool_dec(description="List the agents you've started and what each is doing.")
    def list_agents() -> dict:
        """List your subagents.

        Returns:
            Each subagent's id, name, task title, state and branch.
        """
        agents = []
        for s in session_manager.active:
            if s.parent_id != parent_id:
                continue
            r = build_result(s)
            agents.append({k: r.get(k) for k in ("agent_id", "name", "title", "state", "branch")})
        ended = _ended_children(parent_id, {a["agent_id"] for a in agents})
        return {"agents": agents + ended}

    @_tool_dec(description="Get one of your subagents' current status, changes and latest reply.")
    def check_agent(agent_id: str) -> dict:
        """Check on a subagent.

        Args:
            agent_id: The id spawn_agent returned.

        Returns:
            Its state, task progress, changed files and latest reply.
        """
        child = _child(agent_id)
        if child is None:
            return {"error": f"no running subagent {agent_id!r} of yours"}
        result = build_result(child)
        pending = child._pending_question
        if pending and not pending["event"].is_set():
            result["question"] = pending.get("question")
            result["options"] = pending.get("options")
        return result

    @_tool_dec(description=(
        "Send one of your subagents a message: new instructions, feedback, or the answer "
        "to a question it asked. It's delivered when its current turn ends."
    ), context=True)
    def message_agent(
        agent_id: str, message: str, tool_context: ToolContext | None = None,
    ) -> dict:
        """Message a subagent.

        Args:
            agent_id: The id spawn_agent returned.
            message: What to tell it.

        Returns:
            Whether it was delivered as an answer, sent, or queued.
        """
        child = _child(agent_id)
        if child is None:
            return {"error": f"no running subagent {agent_id!r} of yours"}
        pending = child._pending_question
        if pending and not pending["event"].is_set():
            pending["answer"] = message
            pending["event"].set()
            return {"status": "answered its question"}
        invocation_context = (
            tool_context.invocation_context if tool_context is not None else None
        )
        kwargs = (
            {"invocation_context": invocation_context}
            if invocation_context is not None else {}
        )
        status = _run(session_manager.deliver(
            agent_id, message, source="parent", **kwargs,
        ))
        return {"status": status}

    @_tool_dec(description="Stop one of your subagents. Its work stays on its branch.")
    def stop_agent(agent_id: str) -> dict:
        """Stop a subagent.

        Args:
            agent_id: The id spawn_agent returned.

        Returns:
            Confirmation.
        """
        child = _child(agent_id)
        if child is None:
            return {"error": f"no running subagent {agent_id!r} of yours"}
        result = build_result(child)
        _run(session_manager.stop(agent_id))
        return {"status": "stopped", "branch": result.get("branch")}

    return [spawn_agent, list_agents, check_agent, message_agent, stop_agent]


async def _wait_for_turn(child: Any) -> None:
    """Until the child has started and finished a turn, or is waiting on
    a question."""
    deadline_start = time.monotonic() + 5.0
    while child._task is None and time.monotonic() < deadline_start:
        await asyncio.sleep(0.05)
    while True:
        if child_state(child) in ("idle", "error", "waiting", "limit"):
            return
        await asyncio.sleep(0.1)


def _ended_children(parent_id: str, exclude: set[str]) -> list[dict[str, Any]]:
    """Children that have already ended, from the sessions table."""
    try:
        import json

        from agent_knots.config import db_path
        from agent_knots.storage.db import get_connection

        rows = get_connection(db_path()).execute(
            "SELECT id, data FROM sessions WHERE parent_id = ? AND state = 'ended'",
            (parent_id,),
        ).fetchall()
    except Exception:
        return []
    out = []
    for sid, raw in rows:
        if sid in exclude:
            continue
        try:
            meta = json.loads(raw)
        except Exception:
            meta = {}
        out.append({
            "agent_id": sid, "name": meta.get("name", ""), "title": "",
            "state": "ended", "branch": meta.get("branch"),
        })
    return out
