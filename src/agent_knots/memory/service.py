"""Saving memories: the one path every new memory goes through, whether an
agent calls remember, you add one, the curator finds one, or a task is
approved.

A new memory is compared with its closest existing memories first, and
one of five things happens:

- same thing again: no new memory; the existing one gains this session
  as a source and a little confidence. A clear repeat (very similar
  text) is decided without asking a model. A session that was shown the
  memory (a hint, its own search, recall_memory) and then says it again
  is only echoing it: that's kept in the audit trail as an echo, with no
  extra evidence and no say in a conflict. Otherwise one agent's wrong
  note gets "confirmed" by every later session it was hinted to.
- adds detail: the existing memory gets a new version; the old text stays
  in its history.
- contradicts: sorted into an exception (the old memory stands), a clear
  change (the new one replaces it) or unclear (both kept, in conflict,
  until evidence settles it; see conflicts.py).
- different per workspace: both kept, each narrowed to its workspace.
- new: saved as a new memory.

Every case but a clear repeat needs a judge: a model that reads the new
memory beside its closest matches (curator.make_judge). Without one,
anything that isn't a clear repeat is saved as new.

Each save returns the undo steps for what it changed, which the curator
keeps in Activity.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from agent_knots.memory import conflicts, models
from agent_knots.memory.search import embedding_for
from agent_knots.memory.settings import MemorySettings
from agent_knots.memory.settings import load as load_settings
from agent_knots.memory.store import IN_USE, Memory, MemoryStore, SourceIn, clean_text

logger = logging.getLogger(__name__)

# Cosine similarity at or above which two memories say the same thing.
SAME = 0.92
# Below this, an existing memory isn't close enough to show the judge.
RELATED = 0.5
# How many close memories the judge sees.
JUDGE_CANDIDATES = 5
# Starting confidence by who saved it.
START_CONFIDENCE = {"you": 1.0, "remember": 0.7, "task_summary": 0.6, "curator": 0.5}

CASES = ("same", "adds_detail", "contradicts", "per_workspace", "new")
CONTRADICTIONS = ("exception", "clear_change", "unclear")
UPDATE_SCOPE_ERROR = "An agent can only update memories from the same workspace."


@dataclass
class Candidate:
    """A memory about to be saved, as the judge sees it."""
    hint: str
    summary: str = ""
    points: list[str] = field(default_factory=list)
    kind: str = "fact"
    scope: str = ""
    # What the transcript says about it being a change: "clear" (you said
    # "from now on"), "exception" ("just this once") or "" (no sign).
    change: str = ""
    said_by_user: bool = False
    # The workspace the session it came from was in, for the judge.
    workspace: str = ""

    def text(self) -> str:
        return "\n".join([self.hint, self.summary, *self.points])


@dataclass
class Decision:
    case: str = "new"
    target: str = ""
    contradiction: str = ""
    merged: dict[str, Any] | None = None
    why: str = ""


# (candidate, closest existing memories) -> decision
Judge = Callable[[Candidate, list[Memory]], Decision]


@dataclass
class Saved:
    memory: Memory
    # "added", "repeat", "updated", "replaced", "conflict", "exception",
    # "per_workspace" or "skipped"
    outcome: str
    why: str = ""
    other: Memory | None = None
    undo: list[dict] = field(default_factory=list)
    settled: list[dict] = field(default_factory=list)
    # The session had been shown this memory: not fresh evidence.
    echo: bool = False

    def message(self) -> str:
        m = self.memory
        if self.outcome == "repeat" and self.echo:
            return (f"Already remembered as {m.id} ({m.hint}). You were shown it in this "
                    "session, so saying it again doesn't back it up. If you checked it and it's "
                    f"wrong, call dispute_memory(\"{m.id}\", why).")
        if self.outcome == "repeat":
            return (f"Already remembered as {m.id} ({m.hint}). Added this session as another "
                    f"source; it's now backed up by {m.evidence} sessions. If yours adds detail, "
                    f"call remember again with update_id=\"{m.id}\".")
        if self.outcome == "updated":
            return f"Updated {m.id}. The earlier text is kept in its history."
        if self.outcome == "replaced" and self.other is not None:
            return f"Saved as {m.id}. It replaces {self.other.id}, which is marked no longer true."
        if self.outcome == "conflict" and self.other is not None:
            return (f"Saved as {m.id}, but it contradicts {self.other.id} ({self.other.hint}). "
                    "Both stay in use until later sessions show which holds. If the user said "
                    "it's a change from now on, ask them to confirm it.")
        if self.outcome == "exception" and self.other is not None:
            return (f"Not saved: it reads as an exception to {self.other.id} ({self.other.hint}), "
                    "which still holds.")
        if self.outcome == "skipped":
            return f"Not changed: {self.why}"
        if self.outcome == "per_workspace":
            return f"Saved as {m.id}, for this workspace only; other workspaces do it differently."
        held = " It's held until the user approves it." if m.state == "held" else ""
        return f"Saved as {m.id}.{held}"


def closest(
    store: MemoryStore, cand: Candidate, vec: list[float] | None, scope: str,
    states: tuple[str, ...] = (*IN_USE, "held"), limit: int = JUDGE_CANDIDATES,
) -> list[tuple[Memory, float]]:
    """The memories closest to a candidate, with their similarity (1.0 for
    an identical hint when there are no vectors). Memories scoped to
    another workspace are included: "different per workspace" needs them."""
    out: list[tuple[str, float]] = []
    if vec is not None:
        vectors = store.vectors()
        for mid, (v, _sc, state) in vectors.items():
            if state in states:
                out.append((mid, models.dot(vec, v)))
        out.sort(key=lambda x: -x[1])
        out = out[:limit]
        # Memories still waiting for a vector would be invisible here:
        # keyword matches among them are shown to the judge too.
        waiting = [mid for mid in store.keyword_search(cand.text(), limit) if mid not in vectors]
        found = store.get_many(waiting)
        out += [(mid, RELATED) for mid in waiting if mid in found and found[mid].state in states]
    else:
        hint = cand.hint.strip().lower()
        for rank, mid in enumerate(store.keyword_search(cand.text(), limit * 2)):
            out.append((mid, max(0.0, 0.8 - 0.05 * rank)))
        found = store.get_many([m for m, _ in out])
        out = [(mid, 1.0 if found[mid].hint.strip().lower() == hint else s)
               for mid, s in out if mid in found and found[mid].state in states][:limit]
    mems = store.get_many([m for m, _ in out])
    return [(mems[mid], sim) for mid, sim in out if mid in mems]


def find_same(
    store: MemoryStore, text: str, vec: list[float] | None, scope: str,
    states: tuple[str, ...] = (*IN_USE, "held"),
) -> tuple[Memory | None, float]:
    """The closest stored memory in the same scope, if it's close enough
    to count as the same thing."""
    cand = Candidate(hint=text.split("\n", 1)[0], summary="\n".join(text.split("\n")[1:]))
    for m, sim in closest(store, cand, vec, scope, states, limit=10):
        if m.scope and scope and m.scope != scope:
            continue
        return (m, sim) if sim >= SAME else (None, sim)
    return None, 0.0


def save(
    store: MemoryStore, *, hint: str, summary: str = "", points: list[str] | None = None,
    kind: str = "fact", scope: str = "", source: SourceIn, saved_by: str,
    update_id: str | None = None, settings: MemorySettings | None = None,
    judge: Judge | None = None, change: str = "", said_by_user: bool = False,
    entities: list[dict] | None = None, relations: list[dict] | None = None,
    when: float | None = None,
) -> Saved:
    """saved_by: "you", "remember", "curator" or "task_summary"; it picks
    the starting confidence and, through the approval setting, whether
    the memory is used straight away or held. entities and relations
    (from the curator's reply) go to the knowledge graph, with the free
    ones (workspace, task, files). when: the time it was said (the
    session's, when the curator reads an old one); conflicts count days
    by it."""
    settings = settings or load_settings()
    saved = _save(store, hint=hint, summary=summary, points=points, kind=kind, scope=scope,
                  source=source, saved_by=saved_by, update_id=update_id, settings=settings,
                  judge=judge, change=change, said_by_user=said_by_user, when=when)
    if saved.outcome not in ("exception", "skipped"):
        from agent_knots.memory import graph
        current = store.get(saved.memory.id) or saved.memory
        graph.record_safely(store, current, source, entities=entities, relations=relations,
                            settings=settings)
    return saved


def _save(
    store: MemoryStore, *, hint: str, summary: str, points: list[str] | None, kind: str,
    scope: str, source: SourceIn, saved_by: str, update_id: str | None,
    settings: MemorySettings, judge: Judge | None, change: str, said_by_user: bool,
    when: float | None = None,
) -> Saved:
    hint, summary, points = clean_text(hint, summary, points)
    if not hint:
        raise ValueError("A memory needs a hint: one line saying what it is")
    cand = Candidate(hint, summary, points, kind, scope, change, said_by_user,
                     workspace=source.project_id)
    text = cand.text()

    if update_id:
        return _update(store, update_id, cand, source, saved_by, settings)

    vec, model = embedding_for(text, settings)
    near = closest(store, cand, vec, scope)
    same_scope = [(m, s) for m, s in near if not (m.scope and scope and m.scope != scope)]
    if same_scope and same_scope[0][1] >= SAME:
        return _repeat(store, same_scope[0][0], source, "Very close to an existing memory.", when)

    related = [m for m, s in near if s >= RELATED]
    decision = Decision()
    if judge is not None and related:
        try:
            decision = judge(cand, related)
        except Exception as exc:  # a judge failure must never lose a memory
            logger.warning("memory judge failed, saving as new: %s", exc)
            decision = Decision(why="The judge model failed, so it was saved as new.")
    target = store.get(decision.target) if decision.target else None
    if decision.case != "new" and target is None:
        decision = Decision(why=decision.why)

    def changed_text() -> dict[str, Any]:
        """For a contradiction of a memory that also says other things
        still true: the judge's rewrite of it with the new way, so
        replacing it doesn't lose the rest."""
        merged = decision.merged or {}
        h = str(merged.get("hint") or "").strip()
        if not h:
            return {}
        mh, ms, mp = clean_text(h, str(merged.get("summary") or ""),
                                [str(p) for p in (merged.get("points") or [])])
        mv, mm = embedding_for("\n".join([mh, ms, *mp]), settings)
        return {"hint": mh, "summary": ms, "points": mp, "embedding": mv, "embed_model": mm}

    def create(**over: Any) -> Memory:
        you = saved_by == "you"
        held = not you and settings.starts_held(saved_by)
        args: dict[str, Any] = {
            "kind": kind, "scope": scope, "state": "held" if held else "active", "approved": you,
            "confidence": START_CONFIDENCE.get(saved_by, 0.5), "source": source,
            "embedding": vec, "embed_model": model,
        }
        args.update(over)
        text = {k: args.pop(k) for k in ("hint", "summary", "points") if k in args}
        return store.create(text.get("hint", hint), text.get("summary", summary),
                            text.get("points", points), **args)

    if decision.case == "same" and target is not None:
        return _repeat(store, target, source, decision.why, when)

    # "Different per workspace" only holds across two workspaces. Within
    # one, it's a contradiction the judge couldn't place.
    if (decision.case == "per_workspace" and target is not None
            and (target.scope or _home_workspace(store, target)) == source.project_id):
        decision = Decision("contradicts", target.id, "unclear", why=decision.why)

    if decision.case == "adds_detail" and target is not None:
        merged = decision.merged or {}
        up = Candidate(str(merged.get("hint") or target.hint),
                       str(merged.get("summary") or target.summary),
                       [str(p) for p in (merged.get("points") or target.points)],
                       target.kind, target.scope)
        try:
            saved = _update(store, target.id, up, source, saved_by, settings)
        except ValueError as exc:
            if str(exc) == UPDATE_SCOPE_ERROR:
                decision = Decision("per_workspace", target.id, why=decision.why)
            else:
                return Saved(target, "skipped", str(exc), target)
        else:
            saved.why = decision.why
            return saved

    if decision.case == "per_workspace" and target is not None:
        undo: list[dict] = []
        if not target.scope:
            home = _home_workspace(store, target)
            if home and home != source.project_id:
                undo.append({"op": "fields", "id": target.id, "scope": target.scope})
                store.restore_fields(target.id, scope=home)
        m = create(scope=source.project_id or scope)
        undo.append({"op": "delete", "id": m.id})
        return Saved(m, "per_workspace", decision.why, target, undo)

    if decision.case == "contradicts" and target is not None:
        kind_of = decision.contradiction
        # Your own explicit words outrank the model's reading.
        if change == "clear" and said_by_user:
            kind_of = "clear_change"
        elif change == "exception":
            kind_of = "exception"
        elif kind_of == "clear_change" and not said_by_user:
            # Only you can make a clear change: an agent switching on its
            # own is unclear, and evidence over later sessions decides.
            kind_of = "unclear"
        if kind_of == "exception":
            return Saved(target, "exception", decision.why or "An exception; the old memory stands.", target)
        if kind_of == "clear_change":
            m = create(**changed_text())
            undo = [{"op": "delete", "id": m.id},
                    {"op": "fields", "id": target.id, "state": target.state,
                     "superseded_by": target.superseded_by, "superseded_at": target.superseded_at,
                     "reason": target.reason}]
            store.supersede(target.id, m.id, f"Replaced by {m.id}: a clear change.")
            for c in store.conflicts_for(target.id):
                undo.append({"op": "reopen_conflict", "conflict_id": c.id})
                store.update_conflict(c.id, state="settled", outcome="replaced")
                # The other side was waiting on this one: it's no longer
                # in conflict with anything.
                other = store.get(c.new_id if c.old_id == target.id else c.old_id)
                if other is not None and other.state == "conflict":
                    undo.append({"op": "fields", "id": other.id, "state": other.state})
                    store.restore_fields(other.id, state="active")
            return Saved(m, "replaced", decision.why, target, undo)
        m = create(**changed_text())
        c, undo = conflicts.open_between(store, target.id, m.id)
        m2 = store.get(m.id) or m
        return Saved(m2, "conflict", decision.why, target, [{"op": "delete", "id": m.id}, *undo])

    m = create()
    return Saved(m, "added", decision.why, None, [{"op": "delete", "id": m.id}])


def _echo(store: MemoryStore, m: Memory, source: SourceIn) -> bool:
    """Whether this source only repeats a memory its session was shown."""
    # The user's own words are evidence even in a session that was shown
    # the memory: they're confirming it, not echoing a note.
    return (bool(source.session_id) and source.who not in ("you", "curator:user")
            and store.was_shown(m.id, source.session_id))


def _repeat(store: MemoryStore, m: Memory, source: SourceIn, why: str,
            when: float | None = None) -> Saved:
    before = m.confidence
    already = bool(source.session_id) and store.has_source_session(m.id, source.session_id)
    if _echo(store, m, source):
        undo: list[dict] = []
        if not already:
            store.add_source(m.id, source, kind="echo")
            undo.append({"op": "unsupport", "id": m.id, "session_id": source.session_id})
        return Saved(store.get(m.id) or m, "repeat", why or "Repeated after being shown it.",
                     None, undo, echo=True)
    m2 = store.reinforce(m.id, source)
    undo: list[dict] = []
    if not already and source.session_id:
        undo.append({"op": "unsupport", "id": m.id, "session_id": source.session_id,
                     "confidence": before})
    settled: list[dict] = []
    if source.session_id and not already:
        settled, more = conflicts.on_seen(store, m.id, source.session_id, when)
        undo += more
        m2 = store.get(m.id) or m2
    return Saved(m2, "repeat", why, None, undo, settled)


def _update(store: MemoryStore, memory_id: str, cand: Candidate, source: SourceIn, saved_by: str,
            settings: MemorySettings) -> Saved:
    current = store.get(memory_id)
    if current is None:
        raise LookupError(memory_id)
    if saved_by != "you":
        target_scope = current.scope or _home_workspace(store, current)
        if source.project_id != target_scope:
            raise ValueError(UPDATE_SCOPE_ERROR)
        if current.approved:
            raise ValueError("An agent cannot change a memory approved by the user.")
        if current.state != "active":
            raise ValueError("An agent cannot change a held or inactive memory.")
        scope = current.scope
        approved = False
        state = "held" if settings.starts_held(saved_by) else "active"
        reason = "Updated by an agent; awaiting user approval." if state == "held" else ""
    else:
        scope = cand.scope
        approved = True
        state = "active"
        reason = ""
    prev = store.latest_version_id(memory_id)
    vec, model = embedding_for(cand.text(), settings)
    m = store.update_text(memory_id, hint=cand.hint, summary=cand.summary, points=cand.points,
                          kind=cand.kind, scope=scope,
                          how="adds detail" if saved_by != "you" else "edit",
                          embedding=vec, embed_model=model, approved=approved, state=state,
                          reason=reason)
    undo: list[dict] = [{"op": "fields", "id": memory_id, "approved": current.approved,
                         "state": current.state, "reason": current.reason}]
    if prev is not None:
        undo.append({"op": "restore_version", "id": memory_id, "version": prev})
    if saved_by != "you":
        before = current.confidence
        if _echo(store, current, source):
            if not store.has_source_session(memory_id, source.session_id):
                store.add_source(memory_id, source, kind="echo")
                undo.append({"op": "unsupport", "id": memory_id,
                             "session_id": source.session_id})
        elif source.session_id and not store.has_source_session(memory_id, source.session_id):
            m = store.reinforce(memory_id, source)
            undo.append({"op": "unsupport", "id": memory_id, "session_id": source.session_id,
                         "confidence": before})
        elif not source.session_id:
            store.add_source(memory_id, source)
    undo.append({"op": "restore_sources",
                 "sources": store.update_first_source(memory_id, source)})
    return Saved(store.get(memory_id) or m, "updated", "", None, undo)


def _home_workspace(store: MemoryStore, m: Memory) -> str:
    """The workspace associated with a memory whose explicit scope is empty."""
    for s in reversed(store.sources(m.id)):
        if s.kind == "first":
            return s.project_id
    return ""


def dispute(store: MemoryStore, memory_id: str, why: str, *, who: str,
            session_id: str = "") -> tuple[str, Memory]:
    """An agent checked a memory and found it wrong. Returns (outcome, memory):

    - "held": an agent's (or the curator's) unchecked note goes out of use
      until you look at it, with the reason on it. Unapproved lists it.
    - "flagged": your own or approved memories stay in use; the report goes
      to Activity and confidence drops a little.
    - "unchanged": it was already out of use.

    Either way it's logged in Activity, with undo."""
    why = " ".join(why.split())[:300]
    if not why:
        raise ValueError("Say what you checked and found, in why.")
    m = store.get(memory_id)
    if m is None:
        raise LookupError(memory_id)
    agent = who[6:] if who.startswith("agent:") else who
    if m.state not in IN_USE:
        return "unchanged", m
    first = store.first_sources([m.id]).get(m.id)
    undo = [{"op": "fields", "id": m.id, "state": m.state, "reason": m.reason,
             "confidence": m.confidence}]
    if m.approved or (first is not None and first.who in ("you", "curator:user")):
        store.adjust_confidence(m.id, -0.2)
        outcome = "flagged"
        title = f"{agent} says your memory {m.id} is wrong"
    else:
        store.set_state(m.id, "held", f"Disputed by {agent}: {why}")
        store.adjust_confidence(m.id, -0.3)
        outcome = "held"
        title = f"{agent} disputed {m.id}; it's out of use until you look"
    store.log_activity("dispute", title, why,
                       [{"memory_id": m.id, "hint": m.hint, "outcome": f"disputed ({outcome})",
                         "why": why, "session_id": session_id}], undo)
    return outcome, store.get(m.id) or m
