"""The memory tools agents and the lead get: search_memory, recall_memory
and remember. Each is bound to its session, so it knows the workspace to
search in and what to record as the source."""

from __future__ import annotations

import subprocess
import time
from typing import Any

from strands.tools import tool as _tool_dec

from agent_knots.memory import hints, service
from agent_knots.memory.search import search
from agent_knots.memory.settings import load as load_settings
from agent_knots.memory.store import KINDS, SourceIn

TOOL_NAMES = ("search_memory", "recall_memory", "remember", "memory_about", "dispute_memory")


def _store() -> Any:
    from agent_knots.storage import memory_store

    return memory_store()


def _ago(ts: float | None) -> str:
    if not ts:
        return ""
    days = int((time.time() - ts) // 86400)
    return "today" if days < 1 else f"{days} day{'s' if days != 1 else ''} ago"


def _commits_since(working_dir: str | None, ts: float) -> int | None:
    """Commits made in working_dir's history since ts, or None if it isn't
    a git repo. A note about the code is only as current as its commit."""
    if not working_dir or not ts:
        return None
    try:
        out = subprocess.run(
            ["git", "rev-list", "--count", f"--since={int(ts)}", "HEAD"],
            cwd=working_dir, capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    try:
        return int(out.stdout.strip() or 0)
    except ValueError:
        return None


def source_text(m: Any, working_dir: str | None = None) -> str:
    """Where a memory came from, and how far to trust it, for recall_memory."""
    store = _store()
    first = store.first_sources([m.id]).get(m.id)
    updated = any(s.kind == "update" for s in store.sources(m.id))
    who = "the user"
    if first is not None and first.who.startswith("agent:"):
        who = f"agent {first.who[6:]}"
    elif first is not None and first.who == "curator":
        who = "the curator, from a session transcript"
    elif first is not None and first.who == "curator:user":
        who = "the curator, from what the user said in a session"
    elif first is None:
        who = "unknown"
    where = f" in \"{first.label}\"" if first is not None and first.label else ""
    when = (f" on {time.strftime('%Y-%m-%d', time.localtime(first.ts))}"
            if first is not None and first.ts else "")
    source_action = "last updated by" if updated else "first saved by"
    lines = [f"Source: {source_action} {who}{where}{when}."]
    if m.approved:
        lines.append("The user has checked it.")
    elif first is not None and first.who == "you":
        lines.append("The user added it.")
    elif first is not None and first.who == "curator:user":
        lines.append("The user said it, but hasn't approved this wording.")
    else:
        lines.append("Not checked by the user: it's what an earlier session concluded.")
        if m.kind in ("fact", "howto") and first is not None:
            n = _commits_since(working_dir, first.ts)
            if n:
                lines.append(f"{n} commit{'s' if n != 1 else ''} landed in this repo since it "
                             "was saved: check the code before relying on it.")
    return " ".join(lines)


def recall_text(memory_id: str, working_dir: str | None = None) -> str:
    """A memory as recall_memory shows it."""
    store = _store()
    m = store.get(memory_id.strip())
    if m is None:
        return f"No memory {memory_id!r}."
    head = (f"{m.id} · {hints.KIND_LABEL.get(m.kind, m.kind)} · "
            f"{'everywhere' if not m.scope else 'this workspace'} · "
            f"seen in {m.evidence} session{'s' if m.evidence != 1 else ''} · "
            f"confidence {m.confidence:.2f}")
    parts = [head, "", m.hint]
    if m.summary:
        parts += ["", m.summary]
    if m.points:
        parts += [""] + [f"- {p}" for p in m.points]
    if m.state == "superseded":
        by = f" by {m.superseded_by}" if m.superseded_by else ""
        parts += ["", f"No longer true: replaced{by} {_ago(m.superseded_at)}. {m.reason}".strip()]
    elif m.state == "conflict":
        parts += ["", "A newer memory disagrees with this one and it hasn't settled yet. "
                      "Check before relying on it."]
    elif m.state == "held":
        parts += ["", "Not approved yet: the user hasn't checked this one."
                  + (f" {m.reason}" if m.reason else "")]
    parts += ["", source_text(m, working_dir)]
    return "\n".join(parts)


def make_memory_tools(session_manager: Any, session_id: str, project_id: str | None) -> list[Any]:
    workspace = project_id or ""

    def _working_dir() -> str | None:
        s = session_manager.get(session_id) if session_manager is not None else None
        return getattr(s, "working_dir", None) or None

    def _source(quote: str = "") -> SourceIn:
        s = session_manager.get(session_id) if session_manager is not None else None
        name = getattr(s, "name", "") or "agent"
        label = ""
        task_id = getattr(s, "task_id", "") or ""
        if task_id:
            try:
                from agent_knots.storage import task_store

                task = task_store().get(task_id)
                label = getattr(task, "title", "") or ""
            except Exception:
                label = ""
        return SourceIn(who=f"agent:{name}", session_id=session_id, task_id=task_id,
                        project_id=workspace, label=label or name, quote=quote[:300])

    @_tool_dec(description=(
        "Search long-term memory: the user's preferences, facts about repos, fixes that "
        "worked and mistakes to avoid, saved from earlier sessions. Returns one-line hints "
        "with ids; open one with recall_memory."))
    def search_memory(query: str, limit: int = 5) -> str:
        """Search memory by meaning and keywords.

        Args:
            query: What you want to know, in plain words.
            limit: How many results to return (at most 10).

        Returns:
            Matching memories as one-line hints with ids and scores.
        """
        settings = load_settings()
        result = search(_store(), query, workspace=workspace, limit=max(1, min(10, limit)),
                        settings=settings, diversify=False)
        if not result.hits:
            return "No memories match." + (f" ({result.note})" if result.note else "")
        ids = [h.memory.id for h in result.hits]
        hints.mark_shown(session_id, ids)
        # So repeating one later in this session counts as an echo.
        _store().record_use(ids, session_id, "searched")
        firsts = _store().first_sources(ids)
        lines = [f"- [{h.memory.id}] {h.memory.hint} "
                 f"({hints.KIND_LABEL.get(h.memory.kind, h.memory.kind)}, score {h.score:.2f}; "
                 f"{hints.provenance(h.memory, firsts.get(h.memory.id))})"
                 for h in result.hits]
        return ("\n".join(lines) + "\n\nOpen one with recall_memory(id). Agent notes are "
                "unchecked: verify claims about the code before relying on them, and call "
                "dispute_memory(id, why) for one you find wrong.")

    @_tool_dec(description="Open a memory by its id (such as m-41) to read it in full.")
    def recall_memory(memory_id: str) -> str:
        """Read one memory in full.

        Args:
            memory_id: The memory's id, such as m-41.

        Returns:
            The memory's text, kind, scope, how well it's backed up, and whether it still holds.
        """
        text = recall_text(memory_id, _working_dir())
        m = _store().get(memory_id.strip())
        if m is not None:
            _store().record_use([m.id], session_id, "opened")
        return text

    @_tool_dec(description=(
        "Save something worth knowing beyond this task: a preference the user stated, a fact "
        "about the repo, a fix that worked, or a mistake to avoid. Only save what the user "
        "told you or you checked yourself in this session, not a guess or something a memory "
        "hint said. Code changes: for a fact about the code's state, name the branch. Keep it "
        "short: a one-line hint, a few sentences, up to 5 key points. Never save secrets or keys. "
        f"Today is {time.strftime('%Y-%m-%d')}: write that date, not a guessed one."))
    def remember(
        hint: str, summary: str = "", key_points: list[str] | None = None,
        kind: str = "fact", scope: str = "everywhere", update_id: str = "",
    ) -> str:
        """Save a memory for later sessions.

        Args:
            hint: One line naming it, e.g. "Running pytest needs uv sync --all-extras first".
            summary: A few sentences. Name things instead of saying "it" or "this repo",
                and use real dates, so it still makes sense later.
            key_points: Up to 5 short bullets.
            kind: One of preference, fact, howto, lesson.
            scope: "everywhere" (the default), or "workspace" when it's only true for this repo.
            update_id: To add detail to an existing memory, its id.

        Returns:
            Whether it was saved, matched an existing memory, or updated one.
        """
        kind = kind if kind in KINDS else ("howto" if kind in ("how-to", "how to") else "fact")
        sc = workspace if scope.strip().lower() in ("workspace", "repo", "this workspace") else ""
        try:
            saved = service.save(
                _store(), hint=hint, summary=summary, points=key_points or [], kind=kind,
                scope=sc, source=_source(summary or hint), saved_by="remember",
                update_id=update_id.strip() or None, judge=_judge(),
            )
        except LookupError:
            return f"No memory {update_id!r} to update."
        except ValueError as exc:
            return str(exc)
        hints.mark_shown(session_id, [saved.memory.id])
        if session_manager is not None:
            session_manager.memory_event(session_id, "saved", [saved.memory],
                                         outcome="echo" if saved.echo else saved.outcome)
        return saved.message()

    @_tool_dec(description=(
        "What memory knows about one thing: a repo, tool, library, service, person or area of "
        "code. Lists its relations (with what's no longer true) and the memories about it."))
    def memory_about(entity: str) -> str:
        """Look up one thing in memory's knowledge graph.

        Args:
            entity: Its name, such as "uv" or "the cockpit".

        Returns:
            Its relations to other things and the memories about it, with ids.
        """
        from agent_knots.memory import graph
        return graph.about_text(_store(), entity)

    @_tool_dec(description=(
        "Report a memory you checked and found wrong or out of date, such as a note about the "
        "code that no longer matches it. An agent's note is taken out of use until the user "
        "looks at it; the user's own memories stay, and the user is told. Then save what's "
        "true with remember, if it's worth keeping."))
    def dispute_memory(memory_id: str, why: str) -> str:
        """Mark a memory as wrong.

        Args:
            memory_id: The memory's id, such as m-41.
            why: What you checked and what you found, e.g. "docs/adr/0002.md on main
                already describes the new flow (commit 3f2a1c0)".

        Returns:
            What happened to the memory.
        """
        s = session_manager.get(session_id) if session_manager is not None else None
        name = getattr(s, "name", "") or "agent"
        try:
            outcome, m = service.dispute(_store(), memory_id.strip(), why, who=f"agent:{name}",
                                         session_id=session_id)
        except LookupError:
            return f"No memory {memory_id!r}."
        except ValueError as exc:
            return str(exc)
        if session_manager is not None:
            session_manager.memory_event(session_id, "saved", [m], outcome="disputed")
        if outcome == "held":
            return (f"{m.id} is out of use until the user looks at it. If you know what's "
                    "true instead, save it with remember.")
        if outcome == "flagged":
            return (f"{m.id} came from the user, so it stays in use. Your report is in the "
                    "memory Activity for them. Tell the user what you found.")
        return f"{m.id} is already out of use."

    return [search_memory, recall_memory, remember, memory_about, dispute_memory]


def _judge() -> service.Judge | None:
    """The curator's model judges remember's less clear cases too, when
    the curator is on and a model is set up."""
    from agent_knots.memory import curator, llm
    from agent_knots.memory.settings import load

    settings = load()
    if not settings.curator.enabled:
        return None
    provider = llm.provider_for(settings.curator.provider)
    return curator.make_judge(provider) if provider else None
