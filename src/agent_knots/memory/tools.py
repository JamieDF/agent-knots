"""The memory tools agents and the lead get: search_memory, recall_memory
and remember. Each is bound to its session, so it knows the workspace to
search in and what to record as the source."""

from __future__ import annotations

import time
from typing import Any

from strands.tools import tool as _tool_dec

from agent_knots.memory import hints, service
from agent_knots.memory.search import search
from agent_knots.memory.settings import load as load_settings
from agent_knots.memory.store import KINDS, SourceIn

TOOL_NAMES = ("search_memory", "recall_memory", "remember")


def _store() -> Any:
    from agent_knots.storage import memory_store

    return memory_store()


def _ago(ts: float | None) -> str:
    if not ts:
        return ""
    days = int((time.time() - ts) // 86400)
    return "today" if days < 1 else f"{days} day{'s' if days != 1 else ''} ago"


def recall_text(memory_id: str) -> str:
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
        parts += ["", "Not approved yet: the user hasn't checked this one."]
    return "\n".join(parts)


def make_memory_tools(session_manager: Any, session_id: str, project_id: str | None) -> list[Any]:
    workspace = project_id or ""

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
        hints.mark_shown(session_id, [h.memory.id for h in result.hits])
        lines = [f"- [{h.memory.id}] {h.memory.hint} "
                 f"({hints.KIND_LABEL.get(h.memory.kind, h.memory.kind)}, score {h.score:.2f})"
                 for h in result.hits]
        return "\n".join(lines) + "\n\nOpen one with recall_memory(id)."

    @_tool_dec(description="Open a memory by its id (such as m-41) to read it in full.")
    def recall_memory(memory_id: str) -> str:
        """Read one memory in full.

        Args:
            memory_id: The memory's id, such as m-41.

        Returns:
            The memory's text, kind, scope, how well it's backed up, and whether it still holds.
        """
        text = recall_text(memory_id)
        m = _store().get(memory_id.strip())
        if m is not None:
            _store().record_use([m.id], session_id, "opened")
        return text

    @_tool_dec(description=(
        "Save something worth knowing beyond this task: a preference the user stated, a fact "
        "about the repo, a fix that worked, or a mistake to avoid. Keep it short: a one-line "
        "hint, a few sentences, up to 5 key points. Never save secrets or keys. "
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
            session_manager.memory_event(session_id, "saved", [saved.memory], outcome=saved.outcome)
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

    return [search_memory, recall_memory, remember, memory_about]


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
