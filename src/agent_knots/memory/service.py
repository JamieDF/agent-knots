"""Saving memories: the one path every new memory goes through, whether an
agent calls remember, you add one, or the curator finds one.

A new memory is compared with what's already stored first. A clear repeat
(very similar text) never makes a duplicate: the existing memory gains
this session as another source and a little confidence, and its text
stays as it is. The curator goes further and lets its model judge the
less clear cases (see curator.py).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from agent_knots.memory import models
from agent_knots.memory.search import embedding_for
from agent_knots.memory.settings import MemorySettings
from agent_knots.memory.settings import load as load_settings
from agent_knots.memory.store import IN_USE, Memory, MemoryStore, SourceIn, clean_text

logger = logging.getLogger(__name__)

# Cosine similarity at or above which two memories say the same thing.
SAME = 0.92
# Starting confidence by who saved it.
START_CONFIDENCE = {"you": 1.0, "remember": 0.7, "task_summary": 0.6, "curator": 0.5}


@dataclass
class Saved:
    memory: Memory
    outcome: str   # "added", "repeat" or "updated"

    def message(self) -> str:
        m = self.memory
        if self.outcome == "repeat":
            return (f"Already remembered as {m.id} ({m.hint}). Added this session as another "
                    f"source; it's now backed up by {m.evidence} sessions. If yours adds detail, "
                    f"call remember again with update_id=\"{m.id}\".")
        if self.outcome == "updated":
            return f"Updated {m.id}. The earlier text is kept in its history."
        held = " It's held until the user approves it." if m.state == "held" else ""
        return f"Saved as {m.id}.{held}"


def find_same(
    store: MemoryStore, text: str, vec: list[float] | None, scope: str,
    states: tuple[str, ...] = (*IN_USE, "held"),
) -> tuple[Memory | None, float]:
    """The closest stored memory and its similarity, if it's close enough
    to count as the same thing. Without vectors, only an identical hint
    counts."""
    if vec is not None:
        best, best_sim = None, 0.0
        for mid, (v, sc, state) in store.vectors().items():
            if state not in states or (sc and scope and sc != scope):
                continue
            sim = models.dot(vec, v)
            if sim > best_sim:
                best, best_sim = mid, sim
        if best is not None and best_sim >= SAME:
            return store.get(best), best_sim
        return None, best_sim
    hint = text.split("\n", 1)[0].strip().lower()
    for mid in store.keyword_search(hint, 10):
        m = store.get(mid)
        if m and m.state in states and m.hint.strip().lower() == hint:
            return m, 1.0
    return None, 0.0


def save(
    store: MemoryStore, *, hint: str, summary: str = "", points: list[str] | None = None,
    kind: str = "fact", scope: str = "", source: SourceIn, saved_by: str,
    update_id: str | None = None, settings: MemorySettings | None = None,
) -> Saved:
    """saved_by: "you", "remember", "curator" or "task_summary"; it picks
    the starting confidence and, through the approval setting, whether
    the memory is used straight away or held."""
    settings = settings or load_settings()
    hint, summary, points = clean_text(hint, summary, points)
    if not hint:
        raise ValueError("A memory needs a hint: one line saying what it is")
    text = "\n".join([hint, summary, *points])

    if update_id:
        current = store.get(update_id)
        if current is None:
            raise LookupError(update_id)
        vec, model = embedding_for(text, settings)
        m = store.update_text(update_id, hint=hint, summary=summary, points=points, kind=kind,
                              scope=scope, how="adds detail" if saved_by != "you" else "edit",
                              embedding=vec, embed_model=model)
        if saved_by != "you":
            store.add_source(update_id, source)
        return Saved(m, "updated")

    vec, model = embedding_for(text, settings)
    same, _ = find_same(store, text, vec, scope)
    if same is not None:
        return Saved(store.reinforce(same.id, source), "repeat")

    you = saved_by == "you"
    held = not you and settings.starts_held(saved_by)
    m = store.create(
        hint, summary, points, kind=kind, scope=scope, state="held" if held else "active",
        approved=you, confidence=START_CONFIDENCE.get(saved_by, 0.5), source=source,
        embedding=vec, embed_model=model,
    )
    return Saved(m, "added")
