"""Keeping memory sharp: the nightly tidy pass and the weekly prompt review.

The tidy pass looks at the whole store rather than new transcripts:

- fills in missing embeddings;
- merges clusters of near-duplicates into one clearer memory (asking the
  curator model for the merged text), the others superseded and linked,
  their sources moving to the one kept. A merge that touched an approved
  memory comes out unapproved, so you see it;
- archives memories nobody uses: hinted many times but never opened,
  low confidence and untouched for 90 days, or an exception that faded
  out and went unused for 30 days;
- narrows a memory used everywhere to a workspace when every use of it
  was in that one workspace.

The weekly prompt review turns settled, frequent preferences and lessons
into suggested edits to a prompt (your instructions, or a workspace's).
They wait in Settings → Prompts for Accept or Dismiss: the one place
memory waits for you, because a prompt change affects every agent.

Both log to Activity; the tidy pass with Undo.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import datetime
from typing import Any

from agent_knots.memory import llm, models, search
from agent_knots.memory.models import ModelError
from agent_knots.memory.settings import MemorySettings
from agent_knots.memory.settings import load as load_settings
from agent_knots.memory.store import IN_USE, Memory, MemoryStore
from agent_knots.provider import ProviderConfig

logger = logging.getLogger(__name__)

DAY = 86400
NEVER_OPENED = 20          # hinted this often and never opened: archived
UNUSED_DAYS = 90
LOW_CONFIDENCE = 0.6
FADED_DAYS = 30
NARROW_MIN_USES = 5
MERGE_SIMILARITY = 0.85
MAX_CLUSTERS = 50
MAX_CLUSTER = 5

REVIEW_MIN_EVIDENCE = 3
REVIEW_MIN_CONFIDENCE = 0.75
MAX_SUGGESTIONS = 3


def _store() -> MemoryStore:
    from agent_knots.storage import memory_store
    return memory_store()


def _state() -> dict[str, Any]:
    from agent_knots.memory.curator import _state
    return _state()


def _set_state(**changes: Any) -> None:
    from agent_knots.memory.curator import _set_state
    _set_state(**changes)


# ── tidy ─────────────────────────────────────────────────────────────────

MERGE_SYSTEM = """You merge near-duplicate memories kept for a team of coding agents into ONE \
clearer memory that keeps every true detail from all of them. Don't add anything new. Name \
things instead of "it" or "this repo".

Reply with only a JSON object:
{"hint": "one line, under 120 characters", "summary": "one to three sentences", \
"points": ["up to 5 short key points"]}"""


def _clusters(store: MemoryStore) -> list[list[Memory]]:
    """Groups of in-use memories that say nearly the same thing, in the
    same scope. Greedy: each memory joins at most one group."""
    vecs = {mid: v for mid, (v, _sc, state) in store.vectors().items() if state in ("active",)}
    mems = store.get_many(list(vecs))
    ids = sorted(vecs, key=lambda i: -(mems[i].evidence if i in mems else 0))
    used: set[str] = set()
    out: list[list[Memory]] = []
    for a in ids:
        if a in used or a not in mems:
            continue
        group = [mems[a]]
        for b in ids:
            if b == a or b in used or b not in mems or len(group) >= MAX_CLUSTER:
                continue
            if mems[b].scope != mems[a].scope or mems[b].kind != mems[a].kind:
                continue
            if models.dot(vecs[a], vecs[b]) >= MERGE_SIMILARITY:
                group.append(mems[b])
        if len(group) > 1:
            used.update(m.id for m in group)
            out.append(group)
        if len(out) >= MAX_CLUSTERS:
            break
    return out


def _merge(store: MemoryStore, provider: ProviderConfig, group: list[Memory],
           settings: MemorySettings) -> tuple[dict, list[dict]]:
    keep, rest = group[0], group[1:]
    user = "\n\n".join(m.text() for m in group)
    out = llm.chat_json(provider, MERGE_SYSTEM, user, max_tokens=600)
    hint = str(out.get("hint") or "").strip() or keep.hint
    pts = out.get("points") if isinstance(out.get("points"), list) else keep.points
    undo: list[dict] = []
    prev = store.latest_version_id(keep.id)
    if prev is not None:
        undo.append({"op": "restore_version", "id": keep.id, "version": prev})
    undo.append({"op": "fields", "id": keep.id, "approved": int(keep.approved), "confidence": keep.confidence})
    vec, model = search.embedding_for("\n".join([hint, str(out.get("summary") or ""), *map(str, pts)]), settings)
    store.update_text(keep.id, hint=hint, summary=str(out.get("summary") or keep.summary),
                      points=[str(p) for p in pts], how="merged", embedding=vec, embed_model=model)
    for m in rest:
        undo.append({"op": "fields", "id": m.id, "state": m.state, "superseded_by": m.superseded_by,
                     "superseded_at": m.superseded_at, "reason": m.reason})
        for src in store.sources(m.id):
            if src.session_id:
                store.reinforce(keep.id, src, delta=0.04)
            else:
                store.add_source(keep.id, src)
        store.supersede(m.id, keep.id, f"Merged into {keep.id} by the nightly tidy.")
    if any(m.approved for m in group):
        store.restore_fields(keep.id, approved=0)
    return ({"memory_id": keep.id, "hint": hint, "outcome": "merged",
             "why": f"Merged {', '.join(m.id for m in rest)} into it."}, undo)


def _archive(store: MemoryStore, m: Memory, why: str) -> tuple[dict, list[dict]]:
    undo = [{"op": "fields", "id": m.id, "state": m.state, "reason": m.reason}]
    store.set_state(m.id, "archived", why)
    return {"memory_id": m.id, "hint": m.hint, "outcome": "archived", "why": why}, undo


def _use_workspaces(store: MemoryStore, memory_id: str) -> tuple[int, set[str]]:
    rows = store._conn.execute(
        "SELECT s.project_id AS p FROM memory_uses u LEFT JOIN sessions s ON s.id = u.session_id "
        "WHERE u.memory_id = ? AND u.how IN ('hinted', 'opened')", (memory_id,)).fetchall()
    return len(rows), {r["p"] or "" for r in rows}


def tidy(*, settings: MemorySettings | None = None, store: MemoryStore | None = None,
         now: float | None = None) -> dict[str, Any] | None:
    settings = settings or load_settings()
    store = store or _store()
    now = now or time.time()
    items: list[dict] = []
    undo: list[dict] = []
    counts = {"merged": 0, "into": 0, "archived": 0, "narrowed": 0, "embedded": 0}
    note = ""

    try:
        counts["embedded"] = search.embed_missing(store, settings, 32, 2000)
    except ModelError as exc:
        note = f" Embeddings were down: {exc}"

    provider = llm.provider_for(settings.curator.provider)
    if provider is not None:
        for group in _clusters(store):
            try:
                item, steps = _merge(store, provider, group, settings)
            except ModelError as exc:
                note += f" Merging stopped: {exc}"
                break
            items.append(item)
            undo += steps
            counts["merged"] += len(group)
            counts["into"] += 1

    active, _ = store.list(states=IN_USE, limit=100000)
    for m in active:
        if m.pinned:
            continue
        last = m.last_used or m.created_at
        why = ""
        if m.hinted >= NEVER_OPENED and m.opened == 0:
            why = f"Hinted {m.hinted} times and never opened."
        elif m.confidence < LOW_CONFIDENCE and now - last > UNUSED_DAYS * DAY:
            why = f"Low confidence and unused for {UNUSED_DAYS} days."
        elif m.reason.startswith("An exception to") and now - last > FADED_DAYS * DAY:
            why = f"An exception that faded out, unused for {FADED_DAYS} days."
        if why and m.state == "active":
            item, steps = _archive(store, m, why)
            items.append(item)
            undo += steps
            counts["archived"] += 1
            continue
        if not m.scope and m.state == "active":
            n, spaces = _use_workspaces(store, m.id)
            if n >= NARROW_MIN_USES and len(spaces) == 1 and (ws := next(iter(spaces))):
                undo.append({"op": "fields", "id": m.id, "scope": ""})
                store.restore_fields(m.id, scope=ws)
                items.append({"memory_id": m.id, "hint": m.hint, "outcome": "narrowed",
                              "why": f"All {n} uses were in one workspace."})
                counts["narrowed"] += 1

    _set_state(last_tidy=now, last_tidy_day=datetime.fromtimestamp(now).strftime("%Y-%m-%d"))
    if not items and not counts["embedded"] and not note:
        return None
    parts = []
    if counts["into"]:
        parts.append(f"merged {counts['merged']} near-duplicates into {counts['into']}")
    parts.append(f"archived {counts['archived']} unused")
    if counts["narrowed"]:
        parts.append(f"narrowed {counts['narrowed']} scope{'s' if counts['narrowed'] != 1 else ''}")
    if counts["embedded"]:
        parts.append(f"embedded {counts['embedded']}")
    detail = (" · ".join(parts)).capitalize() + "." + note
    aid = store.log_activity("tidy", "Nightly tidy", detail, items, undo)
    return {"id": aid, "detail": detail}


# ── weekly prompt review ─────────────────────────────────────────────────

REVIEW_SYSTEM = """You review a prompt that every coding agent on a team is given, beside \
settled memories: preferences and lessons seen in many sessions. Suggest an edit ONLY for \
memories that would clearly help every agent and that the prompt doesn't already cover, and \
remove a prompt line only if the memories plainly contradict it. Keep the user's wording and \
order; add short lines in the same style. Suggest nothing if nothing qualifies.

Reply with only a JSON object:
{"new_text": "the whole prompt after your edit, or empty for no change",
 "memory_ids": ["the ids your edit is based on"],
 "reason": "one sentence"}"""


def _targets(store: MemoryStore, dismissed: set[str], pending: set[str]) -> dict[str, list[Memory]]:
    items, _ = store.list(states=("active",), sort="confidence", limit=500)
    out: dict[str, list[Memory]] = {}
    for m in items:
        if m.kind not in ("preference", "lesson") or m.id in dismissed or m.id in pending:
            continue
        if m.evidence < REVIEW_MIN_EVIDENCE or m.confidence < REVIEW_MIN_CONFIDENCE:
            continue
        out.setdefault(f"workspace:{m.scope}" if m.scope else "custom_instructions", []).append(m)
    return out


def prompt_text(target: str) -> tuple[str, str]:
    """(label, current text) of a review target."""
    if target.startswith("workspace:"):
        from agent_knots.storage import project_store
        p = project_store().get(target.split(":", 1)[1])
        if p is None:
            raise LookupError(target)
        return f"{p.name or p.id}: workspace instructions", p.custom_instructions or ""
    from agent_knots import prompt_library
    return "Your instructions", prompt_library.current_text(prompt_library.CUSTOM_INSTRUCTIONS)


def set_prompt_text(target: str, text: str) -> None:
    if target.startswith("workspace:"):
        from agent_knots.storage import project_store
        ps = project_store()
        p = ps.get(target.split(":", 1)[1])
        if p is None:
            raise LookupError(target)
        p.custom_instructions = text
        ps.update(p)
        return
    from agent_knots import prompt_library, prompts
    config = prompts.load_config()
    if prompt_library.apply_text(config, prompt_library.CUSTOM_INSTRUCTIONS, text,
                                 how="suggested by memory review"):
        prompts.save_config(config)


def suggestions(state: str | None = "open") -> list[dict[str, Any]]:
    out = [s for s in _state().get("suggestions", []) if isinstance(s, dict)]
    return [s for s in out if state is None or s.get("state") == state]


def _save_suggestions(items: list[dict]) -> None:
    # Keep open ones and the latest 50 decided ones.
    keep = [s for s in items if s.get("state") == "open"]
    keep += [s for s in items if s.get("state") != "open"][-50:]
    _set_state(suggestions=keep)


def review(*, settings: MemorySettings | None = None, store: MemoryStore | None = None,
           now: float | None = None) -> dict[str, Any] | None:
    settings = settings or load_settings()
    store = store or _store()
    now = now or time.time()
    provider = llm.provider_for(settings.curator.provider)
    _set_state(last_review=now, last_review_week=datetime.fromtimestamp(now).strftime("%G-%V"))
    if provider is None:
        return None
    every = suggestions(None)
    dismissed = set(_state().get("review_dismissed", []))
    pending = {mid for s in every if s.get("state") == "open" for mid in s.get("memory_ids", [])}
    made: list[dict] = []
    for target, mems in _targets(store, dismissed, pending).items():
        if len(made) >= MAX_SUGGESTIONS:
            break
        try:
            label, before = prompt_text(target)
        except LookupError:
            continue
        user = (f"The prompt ({label}):\n<<<\n{before}\n>>>\n\nSettled memories:\n"
                + "\n".join(f"[{m.id}] {m.hint} ({m.kind}, seen in {m.evidence} sessions)"
                            + (f"\n    {m.summary}" if m.summary else "") for m in mems[:20]))
        try:
            out = llm.chat_json(provider, REVIEW_SYSTEM, user, max_tokens=2000)
        except ModelError as exc:
            logger.warning("prompt review failed: %s", exc)
            break
        after = str(out.get("new_text") or "").strip()
        ids = [i for i in (out.get("memory_ids") or []) if i in {m.id for m in mems}]
        if not after or after == before.strip() or not ids:
            continue
        made.append({"id": uuid.uuid4().hex[:10], "target": target, "label": label, "before": before,
                     "after": after, "memory_ids": ids, "reason": str(out.get("reason") or ""),
                     "created_at": now, "state": "open"})
    if made:
        _save_suggestions(every + made)
    detail = (f"{len(made)} suggestion{'s' if len(made) != 1 else ''} for your prompts, waiting in "
              "Settings → Prompts." if made else "Nothing to suggest this week.")
    aid = store.log_activity("review", "Weekly prompt review", detail,
                             [{"memory_id": mid, "hint": "", "outcome": "suggested"} for s in made
                              for mid in s["memory_ids"]])
    return {"id": aid, "detail": detail, "suggestions": made}


def accept(suggestion_id: str, text: str | None = None, *, store: MemoryStore | None = None) -> dict:
    """Put a suggestion into its prompt (text: your edited version) and
    archive the memories it's based on, since the prompt now covers them."""
    store = store or _store()
    every = suggestions(None)
    s = next((x for x in every if x.get("id") == suggestion_id and x.get("state") == "open"), None)
    if s is None:
        raise LookupError(suggestion_id)
    _label, current = prompt_text(s["target"])
    if text is None and current.strip() != s["before"].strip():
        raise ValueError("That prompt changed since this was suggested. Edit it first, or dismiss it.")
    set_prompt_text(s["target"], (text if text is not None else s["after"]).strip())
    items, undo = [], []
    for mid in s["memory_ids"]:
        m = store.get(mid)
        if m is not None and m.state in IN_USE:
            item, steps = _archive(store, m, f"Now covered by {s['label']}.")
            items.append(item)
            undo += steps
    s["state"], s["decided_at"] = "accepted", time.time()
    _save_suggestions(every)
    store.log_activity("you", f"You accepted a prompt suggestion: {s['label']}",
                       f"Archived {len(items)} memories it covers.", items, undo)
    return s


def dismiss(suggestion_id: str) -> dict:
    every = suggestions(None)
    s = next((x for x in every if x.get("id") == suggestion_id and x.get("state") == "open"), None)
    if s is None:
        raise LookupError(suggestion_id)
    s["state"], s["decided_at"] = "dismissed", time.time()
    _save_suggestions(every)
    st = _state()
    dismissed = list(dict.fromkeys([*st.get("review_dismissed", []), *s["memory_ids"]]))
    _set_state(review_dismissed=dismissed[-1000:])
    return s


# ── map and export ───────────────────────────────────────────────────────

def _pca2(vecs: list[list[float]]) -> list[tuple[float, float]]:
    """The first two principal components, by power iteration. Pure
    Python: a few hundred memories of a few hundred dims is quick."""
    n = len(vecs)
    if n == 0:
        return []
    d = len(vecs[0])
    mean = [sum(v[i] for v in vecs) / n for i in range(d)]
    xs = [[v[i] - mean[i] for i in range(d)] for v in vecs]
    comps: list[list[float]] = []
    for k in range(2):
        b = [((i * 7919 + k * 104729) % 97) / 97 - 0.5 for i in range(d)]
        for _ in range(40):
            proj = [sum(x[i] * b[i] for i in range(d)) for x in xs]
            nb = [sum(xs[j][i] * proj[j] for j in range(n)) for i in range(d)]
            for c in comps:
                dot = sum(nb[i] * c[i] for i in range(d))
                nb = [nb[i] - dot * c[i] for i in range(d)]
            norm = sum(x * x for x in nb) ** 0.5 or 1.0
            b = [x / norm for x in nb]
        comps.append(b)
    return [(sum(x[i] * comps[0][i] for i in range(d)), sum(x[i] * comps[1][i] for i in range(d)))
            for x in xs]


def memory_map(store: MemoryStore | None = None, limit: int = 600) -> dict[str, Any]:
    store = store or _store()
    vecs = [(mid, v) for mid, (v, _sc, state) in store.vectors().items()
            if state in (*IN_USE, "held", "archived")][:limit]
    mems = store.get_many([mid for mid, _ in vecs])
    vecs = [(mid, list(v)) for mid, v in vecs if mid in mems]
    pts = _pca2([v for _, v in vecs])
    if pts:
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        sx, sy = (max(xs) - min(xs)) or 1.0, (max(ys) - min(ys)) or 1.0
        pts = [((x - min(xs)) / sx, (y - min(ys)) / sy) for x, y in pts]
    dupes = []
    for i in range(len(vecs)):
        for j in range(i + 1, len(vecs)):
            if models.dot(vecs[i][1], vecs[j][1]) >= MERGE_SIMILARITY:
                dupes.append([vecs[i][0], vecs[j][0]])
    total = store.counts()["total"]
    return {
        "points": [{"id": mid, "x": round(x, 4), "y": round(y, 4), "kind": mems[mid].kind,
                    "scope": mems[mid].scope, "state": mems[mid].state, "hint": mems[mid].hint}
                   for (mid, _), (x, y) in zip(vecs, pts, strict=False)],
        "likely_duplicates": dupes[:50],
        "without_vectors": max(0, total - len(vecs)),
    }


EXPORT_VERSION = 1


def export(store: MemoryStore | None = None) -> dict[str, Any]:
    store = store or _store()
    items, _ = store.list(states=None, limit=100000, sort="new")
    out = []
    for m in items:
        out.append({
            "id": m.id, "hint": m.hint, "summary": m.summary, "points": m.points, "kind": m.kind,
            "scope": m.scope, "state": m.state, "approved": m.approved, "pinned": m.pinned,
            "confidence": m.confidence, "evidence": m.evidence, "created_at": m.created_at,
            "superseded_by": m.superseded_by, "reason": m.reason,
            "sources": [{"who": s.who, "kind": s.kind, "ts": s.ts, "session_id": s.session_id,
                         "task_id": s.task_id, "project_id": s.project_id, "label": s.label,
                         "quote": s.quote} for s in store.sources(m.id)],
        })
    return {"agent_knots_memory": EXPORT_VERSION, "exported_at": time.time(), "memories": out}


def import_(data: Any, *, settings: MemorySettings | None = None,
            store: MemoryStore | None = None) -> dict[str, int]:
    """Add memories from an export. One that's already here (same text)
    is skipped. Ids are new; links between imported memories are kept."""
    from agent_knots.memory.service import find_same
    from agent_knots.memory.store import KINDS, STATES, SourceIn, clean_text

    if not isinstance(data, dict) or not isinstance(data.get("memories"), list):
        raise ValueError("Not a memory export: expected {\"memories\": [...]}")
    settings = settings or load_settings()
    store = store or _store()
    added = skipped = 0
    new_ids: dict[str, str] = {}
    links: list[tuple[str, str]] = []
    for d in data["memories"]:
        if not isinstance(d, dict):
            skipped += 1
            continue
        hint, summary, points = clean_text(str(d.get("hint") or ""), str(d.get("summary") or ""),
                                           [str(p) for p in d.get("points") or []])
        if not hint:
            skipped += 1
            continue
        text = "\n".join([hint, summary, *points])
        vec, model = search.embedding_for(text, settings)
        scope = str(d.get("scope") or "")
        same, _ = find_same(store, text, vec, scope, STATES)
        if same is not None:
            new_ids[str(d.get("id"))] = same.id
            skipped += 1
            continue
        srcs = [s for s in d.get("sources") or [] if isinstance(s, dict)]
        first = srcs[0] if srcs else {}
        m = store.create(
            hint, summary, points, kind=d.get("kind") if d.get("kind") in KINDS else "fact",
            scope=scope, state=d.get("state") if d.get("state") in STATES else "active",
            approved=bool(d.get("approved")), confidence=float(d.get("confidence") or 0.5),
            source=SourceIn(who=str(first.get("who") or "import"), session_id=str(first.get("session_id") or ""),
                            task_id=str(first.get("task_id") or ""), project_id=str(first.get("project_id") or ""),
                            label=str(first.get("label") or "Imported"), quote=str(first.get("quote") or "")),
            embedding=vec, embed_model=model,
        )
        for s in srcs[1:]:
            store.add_source(m.id, SourceIn(who=str(s.get("who") or ""), session_id=str(s.get("session_id") or ""),
                                            task_id=str(s.get("task_id") or ""), project_id=str(s.get("project_id") or ""),
                                            label=str(s.get("label") or ""), quote=str(s.get("quote") or "")))
        fields: dict[str, Any] = {"pinned": int(bool(d.get("pinned")))}
        if int(d.get("evidence") or 1) > 1:
            fields["evidence"] = int(d["evidence"])
        store._set(m.id, **fields)
        new_ids[str(d.get("id"))] = m.id
        if d.get("superseded_by"):
            links.append((m.id, str(d["superseded_by"])))
        added += 1
    for mid, old_target in links:
        if old_target in new_ids:
            store.restore_fields(mid, superseded_by=new_ids[old_target])
    return {"added": added, "skipped": skipped}


# ── schedule ─────────────────────────────────────────────────────────────

def tidy_due(settings: MemorySettings, now: float | None = None) -> bool:
    if not (settings.enabled and settings.upkeep.tidy_enabled):
        return False
    t = datetime.fromtimestamp(now or time.time())
    return t.hour == settings.upkeep.tidy_hour and _state().get("last_tidy_day") != t.strftime("%Y-%m-%d")


def review_due(settings: MemorySettings, now: float | None = None) -> bool:
    if not (settings.enabled and settings.upkeep.review_enabled):
        return False
    t = datetime.fromtimestamp(now or time.time())
    return (t.weekday() == settings.upkeep.review_weekday and t.hour == settings.upkeep.review_hour
            and _state().get("last_review_week") != t.strftime("%G-%V"))


async def run_due() -> None:
    """Called once a minute by the curator loop."""
    settings = load_settings()
    if tidy_due(settings):
        await asyncio.to_thread(tidy, settings=settings)
    if review_due(settings):
        await asyncio.to_thread(review, settings=settings)

