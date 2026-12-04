"""Which knowledge bases a session sees, and the "Related docs" hints.

A knowledge base reaches a session only through its attachments: to
everywhere, a workspace, a workflow role, a role in one workspace, or the
lead. An attachment in "hints" mode gives hints and search; "search" mode
gives search only. Unattached knowledge bases are never searched.

Hints work like memory's: chosen once at session start from the task
text (a prompt layer after Related memories), then per message as a short
note, never showing a session the same chunk twice.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Any

from agent_knots.knowledge.search import KbHit, search
from agent_knots.knowledge.settings import load as load_settings

logger = logging.getLogger(__name__)

MAX_QUERY = 2000
HEADING = "## Related docs"
INTRO = (
    "From knowledge bases the user attached. Open one with read_kb(id) if it looks "
    "relevant. If a doc disagrees with a memory above, go with the memory (it reflects how "
    "things actually work here) and mention the difference."
)


@dataclass
class Who:
    """What a session is, for attachment matching."""

    workspace: str = ""
    role: str = ""  # "lead", a workflow role key, or ""


_lock = threading.Lock()
_who: dict[str, Who] = {}
_start: dict[str, list[KbHit]] = {}
_shown: dict[str, set[str]] = {}


def _store() -> Any:
    from agent_knots.storage import knowledge_store

    return knowledge_store()


def visible(workspace: str | None, role: str | None) -> dict[str, str]:
    """kb id -> mode ("hints" beats "search") for a session."""
    store = _store()
    enabled = {kb.id for kb in store.list_kbs() if kb.enabled}
    out: dict[str, str] = {}
    for a in store.attachments():
        if a.kb_id not in enabled or not a.applies(workspace or "", role or ""):
            continue
        if out.get(a.kb_id) != "hints":
            out[a.kb_id] = a.mode
    return out


def register(session_id: str, workspace: str | None, role: str | None) -> None:
    with _lock:
        _who[session_id] = Who(workspace or "", role or "")


def who(session_id: str) -> Who:
    with _lock:
        return _who.get(session_id, Who())


def _line(h: KbHit) -> str:
    where = h.chunk.heading or h.document.title or h.document.path
    return f"- [{h.ref}] {where} ({h.kb_name})"


def render(hits: list[KbHit], *, heading: bool = True) -> str:
    if not hits:
        return ""
    lines = [HEADING, INTRO] if heading else []
    lines += [_line(h) for h in hits]
    return "\n".join(lines)


def _find(session_id: str, query: str) -> list[KbHit]:
    settings = load_settings()
    if not settings.enabled or settings.hints.limit <= 0:
        return []
    w = who(session_id)
    kb_ids = [k for k, mode in visible(w.workspace, w.role).items() if mode == "hints"]
    if not kb_ids:
        return []
    with _lock:
        shown = set(_shown.get(session_id, set()))
    hits = search(
        _store(),
        query[:MAX_QUERY],
        kb_ids,
        limit=settings.hints.limit,
        exclude=shown,
        settings=settings,
    ).hits
    if hits:
        mark_shown(session_id, [h.chunk.id for h in hits])
        _store().record_use([h.chunk.id for h in hits], session_id, "hinted")
    return hits


def prepare_start(
    session_id: str, query: str, workspace: str | None, role: str | None
) -> list[KbHit]:
    """Remember what the session is, and pick its start hints. Blocking
    (it may call the embedding endpoint)."""
    register(session_id, workspace, role)
    if not query.strip():
        return []
    try:
        hits = _find(session_id, query)
    except Exception:
        logger.exception("knowledge: start hints failed for %s", session_id)
        return []
    with _lock:
        _start[session_id] = hits
    return hits


def for_message(session_id: str, message: str) -> list[KbHit]:
    try:
        return _find(session_id, message)
    except Exception:
        logger.exception("knowledge: message hints failed for %s", session_id)
        return []


def message_note(hits: list[KbHit]) -> str:
    if not hits:
        return ""
    return (
        "[Related docs for this message. Open one with read_kb(id) if it looks relevant.]\n"
        + "\n".join(_line(h) for h in hits)
    )


def start_layer(ctx: Any) -> Any:
    """Prompt layer: the start hints chosen for this session."""
    from agent_knots.prompts import PromptLayer

    session_id = getattr(ctx, "session_id", "")
    with _lock:
        hits = list(_start.get(session_id, []))
    if not hits:
        return None
    return PromptLayer(
        "knowledge",
        "Related docs",
        render(hits),
        f"knowledge · {len(hits)} of {load_settings().hints.limit}",
    )


def mark_shown(session_id: str, chunk_ids: list[str]) -> None:
    with _lock:
        _shown.setdefault(session_id, set()).update(chunk_ids)


def forget(session_id: str) -> None:
    with _lock:
        _start.pop(session_id, None)
        _shown.pop(session_id, None)
        _who.pop(session_id, None)
