"""Unclear contradictions, and how they settle on their own.

When the curator can't tell whether a contradiction is a one-off or a
real change, both memories stay in use, linked as in conflict. The old
one loses a little confidence and the new one starts low. Then evidence
decides:

- the new way shows up again in `needed` later sessions on different
  days: it replaces the old one, which is marked no longer true;
- the old way shows up again first: the new one was an exception, and
  fades out (it keeps a low confidence, and the tidy pass archives it
  once it goes unused).

`needed` is 2, plus 1 for every 5 sessions the old memory was seen in,
so one odd session can't knock out an established preference. You can
also settle one by hand: keep old, take new, or keep both.
"""

from __future__ import annotations

import time
from datetime import datetime

from agent_knots.memory.store import Conflict, MemoryStore

# What an unclear contradiction does to confidence on each side.
OLD_PENALTY = 0.07
NEW_START = 0.4
FADED = 0.2


def needed_for(evidence: int) -> int:
    return 2 + max(0, evidence) // 5


def day(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts or time.time()).strftime("%Y-%m-%d")


def open_between(store: MemoryStore, old_id: str, new_id: str) -> tuple[Conflict, list[dict]]:
    """Link two memories as in conflict. Returns the conflict and the undo
    steps for it."""
    old = store.get(old_id)
    new = store.get(new_id)
    assert old is not None and new is not None
    undo: list[dict] = [{"op": "fields", "id": old.id, "state": old.state, "confidence": old.confidence}]
    store.restore_fields(old.id, state="conflict", confidence=max(0.0, old.confidence - OLD_PENALTY))
    new_state = "conflict" if new.state != "held" else "held"
    store.restore_fields(new.id, state=new_state, confidence=min(new.confidence, NEW_START))
    c = store.open_conflict(old.id, new.id, needed_for(old.evidence))
    undo.append({"op": "delete_conflict", "conflict_id": c.id})
    return c, undo


def settle(store: MemoryStore, c: Conflict, outcome: str) -> list[dict]:
    """outcome: "take_new", "keep_old" or "both". Returns undo steps."""
    old, new = store.get(c.old_id), store.get(c.new_id)
    undo: list[dict] = [{"op": "reopen_conflict", "conflict_id": c.id}]
    for m in (old, new):
        if m is not None:
            undo.append({"op": "fields", "id": m.id, "state": m.state, "confidence": m.confidence,
                         "superseded_by": m.superseded_by, "superseded_at": m.superseded_at,
                         "reason": m.reason})
    if outcome == "take_new":
        if new is not None and new.state == "conflict":
            store.restore_fields(new.id, state="active", confidence=max(new.confidence, 0.6))
        if old is not None:
            store.supersede(old.id, c.new_id, f"Replaced by {c.new_id}.")
    elif outcome == "keep_old":
        if old is not None and old.state == "conflict":
            store.restore_fields(old.id, state="active")
        if new is not None and new.state == "conflict":
            store.restore_fields(new.id, state="active", confidence=min(new.confidence, FADED),
                                 reason=f"An exception to {c.old_id}.")
    elif outcome == "both":
        for m in (old, new):
            if m is not None and m.state == "conflict":
                store.restore_fields(m.id, state="active")
    else:
        raise ValueError(f"Unknown outcome {outcome!r}")
    store.update_conflict(c.id, state="settled", outcome=outcome, settled_at=time.time())
    return undo


def on_seen(store: MemoryStore, memory_id: str, session_id: str,
            when: float | None = None) -> tuple[list[dict], list[dict]]:
    """A memory was backed up again by a session. Moves any open conflict
    it's part of along. Returns (what happened, undo steps)."""
    happened: list[dict] = []
    undo: list[dict] = []
    for c in store.conflicts_for(memory_id):
        if memory_id == c.old_id:
            undo += settle(store, c, "keep_old")
            happened.append({"conflict": c.id, "outcome": "keep_old", "memory_id": c.old_id,
                             "why": "The old way showed up again first, so the new one was an exception."})
            continue
        if any(s.get("session_id") == session_id for s in c.seen):
            continue
        undo.append({"op": "conflict_seen", "conflict_id": c.id, "seen": list(c.seen)})
        c.seen.append({"session_id": session_id, "day": day(when)})
        store.update_conflict(c.id, seen=c.seen)
        if c.days_seen() >= c.needed:
            undo += settle(store, c, "take_new")
            happened.append({"conflict": c.id, "outcome": "take_new", "memory_id": c.new_id,
                             "why": f"The new way showed up in {c.days_seen()} more sessions on different days."})
        else:
            happened.append({"conflict": c.id, "outcome": "progress", "memory_id": c.new_id,
                             "why": f"New way seen {c.days_seen()} of {c.needed} times needed."})
    return happened, undo


def apply_undo(store: MemoryStore, steps: list[dict]) -> None:
    """Run undo steps, newest first. Steps that no longer apply (a memory
    deleted since) are skipped."""
    for step in reversed(steps):
        op = step.get("op")
        try:
            if op == "delete":
                store.delete(step["id"])
            elif op == "restore_version":
                store.restore(step["id"], int(step["version"]))
            elif op == "restore_sources":
                store.restore_sources(step["sources"])
            elif op == "fields":
                fields = {k: v for k, v in step.items() if k not in ("op", "id")}
                store.restore_fields(step["id"], **fields)
            elif op == "unsupport":
                store.remove_support(step["id"], step["session_id"])
                if "confidence" in step:
                    store.restore_fields(step["id"], confidence=step["confidence"])
            elif op == "delete_conflict":
                store.delete_conflict(int(step["conflict_id"]))
            elif op == "reopen_conflict":
                store.update_conflict(int(step["conflict_id"]), state="open", outcome="", settled_at=None)
            elif op == "conflict_seen":
                store.update_conflict(int(step["conflict_id"]), seen=step["seen"])
        except LookupError:
            continue
