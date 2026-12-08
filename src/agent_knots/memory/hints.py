"""Hints: how memories reach agents without filling their prompts.

At session start, memories matching the task (or the session's own
prompt) become a "Related memories" part of the system prompt: one line
each, with an id the agent can open with recall_memory. After that, each
message gets its own search, and new matches arrive as a short note on
that message rather than a prompt rewrite, so the prompt stays stable.
A session is never shown the same memory twice.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from agent_knots.memory.search import Hit, search
from agent_knots.memory.settings import load as load_settings

logger = logging.getLogger(__name__)

MAX_QUERY = 2000
KIND_LABEL = {"howto": "how-to"}

_lock = threading.Lock()
# session id -> the hits chosen at start, and every memory id shown so far.
_start: dict[str, list[Hit]] = {}
_shown: dict[str, set[str]] = {}


def _store() -> Any:
    from agent_knots.storage import memory_store

    return memory_store()


# Said with every set of hints: a hint is what an earlier session
# believed, and an agent's belief about code goes stale as the code moves.
CAUTION = ("Notes from agents are what an earlier session concluded, not checked facts, and "
           "the code may have changed since. Check anything about the current state of the "
           "code before you rely on it or repeat it; if one turns out wrong, call "
           "dispute_memory(id, why) so later sessions aren't told it again.")


def provenance(m: Any, first: Any | None) -> str:
    """Who it came from and whether anyone checked it, in a few words."""
    if m.approved:
        return "checked by the user"
    if first is not None and first.who == "you":
        return "from the user"
    if first is not None and first.who == "curator:user":
        day = time.strftime("%Y-%m-%d", time.localtime(first.ts)) if first.ts else ""
        return f"the user said so{' on ' + day if day else ''}"
    # A date, not "3 days ago": the start hints sit in the system prompt,
    # which should read the same on every turn.
    when = ""
    if first is not None and first.ts:
        when = time.strftime("%Y-%m-%d", time.localtime(first.ts))
    return f"agent note{' from ' + when if when else ''}, unchecked"


def _line(h: Hit, first: Any | None = None) -> str:
    m = h.memory
    seen = f", seen in {m.evidence} sessions" if m.evidence > 1 else ""
    line = (f"- [{m.id}] {m.hint} ({KIND_LABEL.get(m.kind, m.kind)}{seen}; "
            f"{provenance(m, first)})")
    if m.state == "conflict":
        others = [c.new_id if c.old_id == m.id else c.old_id for c in _store().conflicts_for(m.id)]
        see = f" (see [{others[0]}])" if others else ""
        line += (f"\n  ↳ may have changed recently: another memory disagrees{see}. "
                 "Check before relying on it.")
    return line


def render(hits: list[Hit], *, heading: bool = True) -> str:
    """The hint lines, with the top match's full text inlined when the
    settings ask for it and it scores high enough."""
    if not hits:
        return ""
    settings = load_settings()
    firsts = _firsts(hits)
    lines = []
    if heading:
        lines += ["## Related memories",
                  "These may help. Open one with recall_memory(id) if it looks relevant. "
                  + CAUTION]
    for i, h in enumerate(hits):
        if i == 0 and settings.hints.inline_strong and h.relevance >= settings.hints.inline_above:
            lines.append(_line(h, firsts.get(h.memory.id)))
            lines.append("  " + h.memory.text().replace("\n", "\n  "))
        else:
            lines.append(_line(h, firsts.get(h.memory.id)))
    return "\n".join(lines)


def _firsts(hits: list[Hit]) -> dict[str, Any]:
    try:
        return _store().first_sources([h.memory.id for h in hits])
    except Exception:
        logger.exception("memory: reading hint sources failed")
        return {}


def _find(session_id: str, query: str, workspace: str | None) -> list[Hit]:
    settings = load_settings()
    if not settings.enabled or settings.hints.limit <= 0:
        return []
    with _lock:
        shown = set(_shown.get(session_id, set()))
    result = search(_store(), query[:MAX_QUERY], workspace=workspace or "",
                    limit=settings.hints.limit, exclude=shown, settings=settings)
    hits = result.hits
    if hits:
        with _lock:
            _shown.setdefault(session_id, set()).update(h.memory.id for h in hits)
        _store().record_use([h.memory.id for h in hits], session_id, "hinted")
    return hits


def prepare_start(session_id: str, query: str, workspace: str | None) -> list[Hit]:
    """Pick the start hints for a session. Call once, before the prompt
    is first built; blocking (it may call the embedding endpoint)."""
    if not query.strip():
        return []
    try:
        hits = _find(session_id, query, workspace)
    except Exception:
        logger.exception("memory: start hints failed for %s", session_id)
        return []
    with _lock:
        _start[session_id] = hits
    return hits


def for_message(session_id: str, message: str, workspace: str | None) -> list[Hit]:
    """New hints for one message: matches this session hasn't been shown."""
    try:
        return _find(session_id, message, workspace)
    except Exception:
        logger.exception("memory: message hints failed for %s", session_id)
        return []


def message_note(hits: list[Hit]) -> str:
    """The note added to the agent's copy of a message."""
    if not hits:
        return ""
    firsts = _firsts(hits)
    return ("[Related memories for this message. Open one with recall_memory(id) if it "
            "looks relevant. Agent notes are unchecked: verify claims about the code, and if you "
            "find one wrong, call dispute_memory(id, why) so it isn't hinted again.]\n"
            + "\n".join(_line(h, firsts.get(h.memory.id)) for h in hits))


def start_layer(ctx: Any) -> Any:
    """Prompt layer provider (prompts.register_layer_provider): the start
    hints chosen for this session. Never searches by itself, so the
    per-turn prompt rebuild stays cheap."""
    from agent_knots.prompts import PromptLayer

    session_id = getattr(ctx, "session_id", "")
    with _lock:
        hits = list(_start.get(session_id, []))
    if not hits:
        return None
    return PromptLayer("memory", "Related memories", render(hits),
                       f"memory · {len(hits)} of {load_settings().hints.limit}")


def mark_shown(session_id: str, memory_ids: list[str]) -> None:
    with _lock:
        _shown.setdefault(session_id, set()).update(memory_ids)


def forget(session_id: str) -> None:
    with _lock:
        _start.pop(session_id, None)
        _shown.pop(session_id, None)
