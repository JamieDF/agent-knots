"""The curator: memory's "subconscious". A background job inside the
server, not a visible agent session.

On a schedule (every 2 hours by default) it reads the part of each
idle or ended session's transcript it hasn't read yet, asks the curator
model what's worth remembering beyond that task, and saves each find
through the same path as remember (service.save), with the session as
its source. A cursor per session (memory_cursors) means nothing is read
twice.

It never reads old sessions on its own: the scheduled pass only reads
sessions active since memory's curator first ran. Older ones wait for
"Read now" on the Memory page, which reads everything unread, oldest
first (in the order things were said), and can be stopped.

When you approve a task, it also writes a short lesson about what was
done and why, scoped to that task's workspace (summarize_task).

Every pass is logged in Activity with its changes and an Undo.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from agent_knots.memory import llm, service
from agent_knots.memory.models import ModelError
from agent_knots.memory.settings import MemorySettings
from agent_knots.memory.settings import load as load_settings
from agent_knots.memory.store import KINDS, Memory, MemoryStore, SourceIn
from agent_knots.provider import ProviderConfig

logger = logging.getLogger(__name__)

# A live session counts as idle once nothing has happened for this long.
IDLE_SECONDS = 10 * 60
# Transcript text sent to the model at a time.
CHUNK_CHARS = 12_000
# At most this many chunks a session a pass (the rest waits for the next).
MAX_CHUNKS = 12
# Tool output longer than this is left out; shorter output is cut to SHOW.
TOOL_OUTPUT_SKIP = 4_000
TOOL_OUTPUT_SHOW = 400
MAX_FINDS = 5

# Anything shaped like a credential, stripped before the model sees it.
_SECRET_PATTERNS = [
    re.compile(r"\b(sk|pk|rk)-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-]{16,}"),
    re.compile(r"(?i)((?:api[_-]?key|token|secret|password|passwd)[\"']?\s*[:=]\s*[\"']?)[^\s\"',;]{6,}"),
]


def scrub(text: str) -> str:
    for pat in _SECRET_PATTERNS:
        if pat.groups:
            text = pat.sub(lambda m: f"{m.group(1)} [redacted]" if m.group(1).lower() == "bearer"
                           else f"{m.group(1)}[redacted]", text)
        else:
            text = pat.sub("[redacted]", text)
    return text


def _cut(text: str, n: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def render_event(e: dict[str, Any]) -> str:
    """One transcript event as a line for the curator model, or "" for
    events it doesn't need (thinking, memory markers, state changes)."""
    kind, msg = e.get("type"), str(e.get("message") or "")
    if kind == "user":
        return f"USER: {msg}"
    if kind == "steer":
        return f"USER (steering): {msg}"
    if kind == "message":
        return f"AGENT: {msg}"
    if kind in ("ask", "blocker"):
        return f"AGENT asked: {msg}"
    if kind == "error":
        return f"ERROR: {_cut(e.get('error') or msg, 300)}"
    if kind == "tool_call" and e.get("tool_call"):
        tc = e["tool_call"]
        args = json.dumps(tc.get("args") or {}, default=str)
        return f"AGENT ran {tc.get('name')}({_cut(args, 300)})"
    if kind == "tool_result":
        r = e.get("tool_result") or {}
        out = "\n".join(str(r.get(k) or "") for k in ("stdout", "stderr", "error")).strip() or msg
        if not out:
            return ""
        if len(out) > TOOL_OUTPUT_SKIP:
            return "  → (long output left out)"
        return f"  → {_cut(out, TOOL_OUTPUT_SHOW)}"
    return ""


def transcript_lines(
    events: list[tuple[int, dict[str, Any]]], opening: str = "",
) -> list[tuple[int, str]]:
    """(event id, line) pairs for the curator model. The agent's replies
    are stored as streamed pieces, often a token each, so consecutive
    message events are joined into one AGENT line (events that render to
    nothing, such as thinking, don't break a run). opening: the prompt the
    session was started with, which has no event of its own."""
    out: list[tuple[int, str]] = []
    if opening.strip() and events:
        out.append((events[0][0], f"USER: {opening.strip()}"))
    reply: list[str] = []
    reply_id = 0

    def flush() -> None:
        text = "".join(reply).strip()
        if text:
            out.append((reply_id, f"AGENT: {text}"))
        reply.clear()

    # A streamed tool call is stored twice, first with empty args: keep
    # only the last copy of each call.
    last_call = {str((e.get("tool_call") or {}).get("id")): eid for eid, e in events
                 if e.get("type") == "tool_call" and (e.get("tool_call") or {}).get("id")}
    for eid, e in events:
        if e.get("type") == "tool_call":
            cid = str((e.get("tool_call") or {}).get("id") or "")
            if cid and last_call.get(cid) != eid:
                continue
        if e.get("type") == "message":
            if not reply:
                reply_id = eid
            reply.append(str(e.get("message") or ""))
            continue
        line = render_event(e)
        if not line:
            continue
        flush()
        out.append((eid, line))
    flush()
    return out


def chunks(lines: list[tuple[int, str]]) -> list[tuple[int, int, str]]:
    """Cut (event id, line) pairs into (first id, last id, text) chunks."""
    out: list[tuple[int, int, str]] = []
    buf: list[str] = []
    first = last = 0
    size = 0
    for eid, line in lines:
        if buf and size + len(line) > CHUNK_CHARS:
            out.append((first, last, "\n".join(buf)))
            buf, size = [], 0
        if not buf:
            first = eid
        buf.append(line[:CHUNK_CHARS])
        size += len(line) + 1
        last = eid
    if buf:
        out.append((first, last, "\n".join(buf)))
    return out


# ── the model's two jobs ─────────────────────────────────────────────────

EXTRACT_SYSTEM = """You are the memory curator for a team of coding agents. You read part of a \
session transcript between a user and an agent, and pick out what is worth remembering for \
FUTURE sessions, beyond this one task:
- preference: how the user likes things done ("commit as Jamie", "small PRs")
- fact: lasting facts about the repo, setup or tools ("the e2e server runs on port 8090")
- howto: a way of doing something that worked ("run pytest with uv run pytest -q")
- lesson: a mistake to avoid, and why

Leave out: anything only about this task's progress, things any agent already knows, guesses, \
and secrets or keys. Leave out an agent's claims about the current state of the code (a file is \
stale, a feature is missing or broken, a branch isn't merged) unless the excerpt shows it \
checking; code changes, and an unchecked claim spreads to every later session. Leave out what \
the agent only repeats from a memory hint it was given: that isn't new evidence. \
Do include a lasting rule or fact again when this excerpt shows it again, \
or shows a different way of doing it: memory counts each session that backs something up. Most excerpts hold nothing worth keeping; then return an empty list. Keep \
at most 5, the most useful first.

Write each so it makes sense on its own later: name things instead of "it" or "this repo", and \
use real dates.

Reply with only a JSON object:
{"memories": [{
  "hint": "one line, under 120 characters",
  "summary": "one to three sentences",
  "points": ["up to 5 short key points"],
  "kind": "preference | fact | howto | lesson",
  "scope": "everywhere | workspace (only true for this repo)",
  "quote": "the few words in the transcript that show it",
  "change": "clear if the user says it's a change from now on, exception if they say it's a one-off, else empty",
  "entities": [{"name": "a thing it's about: a repo, tool, library, service, person or area of code",
                "type": "repo | tool | library | service | person | area | concept"}],
  "relations": [{"from": "entity name", "rel": "a short verb phrase, e.g. uses, replaced, runs on",
                 "to": "entity name"}]
}]}"""

JUDGE_SYSTEM = """You compare a new memory with the closest memories already stored, for a team \
of coding agents. Decide which ONE case it is:
- same: it says the same thing as one existing memory (wording may differ)
- adds_detail: it's about the same thing as one existing memory and adds something true that a \
future session would need; give the merged text. The merged hint stays one line under 120 \
characters and still says plainly what the memory is; put detail in the summary and points. \
Passing details (a version number, a path seen once) aren't worth adding: call that same
- contradicts: it disagrees with one existing memory
- per_workspace: it disagrees with one, but because they're about different repos or workspaces
- new: none of the above

For contradicts, if the existing memory also says other things that still hold, give "merged": \
the existing memory rewritten with the new way in place of the old, keeping everything else.

Workspaces: a memory with a workspace is only true there. Two memories that disagree but come \
from different workspaces are per_workspace; from the same workspace, they contradict.

For contradicts, also say which kind:
- exception: a one-off ("just this once", "for this PR", tied to one task)
- clear_change: the user said plainly it's a change ("from now on", "we've switched to", "stop doing X")
- unclear: anything in between, such as an agent inferring it

Reply with only a JSON object:
{"case": "...", "target": "the existing memory's id, or empty for new",
 "contradiction": "exception | clear_change | unclear, or empty",
 "merged": {"hint": "...", "summary": "...", "points": ["..."]} for adds_detail, or as above,
 "why": "one short sentence"}"""

SUMMARY_SYSTEM = """A task was just approved. From its transcript, write ONE short lesson for \
future agents working in the same repo: what was done and why, and anything that would help \
next time (where things are, what to watch out for). Don't describe the task's progress step by \
step. Name things instead of "it" or "this repo".

Reply with only a JSON object:
{"hint": "one line, under 120 characters", "summary": "two to four sentences", \
"points": ["up to 5 short key points"]}"""


def _memory_line(m: Memory) -> str:
    scope = f"workspace {m.scope}" if m.scope else "everywhere"
    parts = [f"[{m.id}] {m.hint}", f"({m.kind}, {scope}, seen in {m.evidence} sessions)"]
    if m.summary:
        parts.append(f"\n    {m.summary}")
    return " ".join(parts)


def make_judge(provider: ProviderConfig) -> service.Judge:
    def judge(cand: service.Candidate, near: list[Memory]) -> service.Decision:
        user = (
            "New memory:\n"
            f"  {cand.hint}\n  {cand.summary}\n"
            + "".join(f"  - {p}\n" for p in cand.points)
            + f"  kind: {cand.kind}; said by the user: {'yes' if cand.said_by_user else 'no'}"
            + (f"; from a session in workspace {cand.workspace}" if cand.workspace else "")
            + (f"; the transcript marks it as: {cand.change}" if cand.change else "")
            + "\n\nClosest existing memories:\n"
            + "\n".join(_memory_line(m) for m in near)
        )
        out = llm.chat_json(provider, JUDGE_SYSTEM, user, max_tokens=600)
        case = str(out.get("case") or "new")
        target = str(out.get("target") or "")
        if case not in service.CASES or (case != "new" and target not in {m.id for m in near}):
            return service.Decision(why=str(out.get("why") or ""))
        merged = out.get("merged") if isinstance(out.get("merged"), dict) else None
        contra = str(out.get("contradiction") or "")
        return service.Decision(case=case, target=target,
                                contradiction=contra if contra in service.CONTRADICTIONS else "unclear",
                                merged=merged, why=str(out.get("why") or ""))
    return judge


def extract(provider: ProviderConfig, text: str, label: str, day: str = "",
            workspace: str = "") -> list[dict[str, Any]]:
    # The model can't know the date, and invents one when asked for real
    # dates without it. Without the workspace it names the repo after
    # whatever the session talked about.
    when = f"\nDate of this excerpt: {day}" if day else ""
    where = f"\nWorkspace (repo): {workspace}" if workspace else ""
    user = f"Session: {label}{where}{when}\n\nTranscript excerpt:\n{text}"
    out = llm.chat_json(provider, EXTRACT_SYSTEM, user, max_tokens=1500)
    found = out.get("memories")
    if not isinstance(found, list):
        return []
    clean: list[dict[str, Any]] = []
    for f in found[:MAX_FINDS]:
        if not isinstance(f, dict) or not str(f.get("hint") or "").strip():
            continue
        kind = str(f.get("kind") or "fact").replace("how-to", "howto")
        pts = f.get("points") if isinstance(f.get("points"), list) else []
        clean.append({
            "hint": scrub(str(f["hint"])), "summary": scrub(str(f.get("summary") or "")),
            "points": [scrub(str(p)) for p in pts][:5],
            "kind": kind if kind in KINDS else "fact",
            "workspace": str(f.get("scope") or "").lower().startswith("workspace"),
            "quote": scrub(str(f.get("quote") or ""))[:300],
            "change": str(f.get("change") or "") if f.get("change") in ("clear", "exception") else "",
            "entities": [e for e in (f.get("entities") or []) if isinstance(e, dict)][:8],
            "relations": [r for r in (f.get("relations") or []) if isinstance(r, dict)][:8],
        })
    return clean


# ── reading sessions ─────────────────────────────────────────────────────

@dataclass
class Unread:
    session_id: str
    last_event: int
    last_ts: float
    cursor: int
    state: str
    task_id: str
    project_id: str
    label: str
    prompt: str = ""


def _conn():
    from agent_knots.config import db_path
    from agent_knots.storage.db import get_connection
    return get_connection(db_path())


def unread_sessions(*, since: float | None = None, idle_only: bool = True) -> list[Unread]:
    """Sessions with conversation the curator hasn't read, oldest first:
    read in the order things were said, so an old session can't look
    like it contradicts what a newer one already changed.
    since: only sessions active at or after this time. idle_only: leave
    out live sessions that were active in the last IDLE_SECONDS."""
    rows = _conn().execute(
        "SELECT e.session_id AS sid, MAX(e.id) AS last_id, MAX(e.ts) AS last_ts, "
        "COALESCE(c.last_event, 0) AS cur, s.state AS state, s.task_id AS task_id, "
        "s.project_id AS project_id, s.data AS data "
        "FROM session_events e "
        "LEFT JOIN memory_cursors c ON c.session_id = e.session_id "
        "LEFT JOIN sessions s ON s.id = e.session_id "
        "GROUP BY e.session_id "
        "HAVING SUM(e.id > COALESCE(c.last_event, 0) AND e.type IN ('user', 'message')) > 0 "
        "ORDER BY last_ts ASC"
    ).fetchall()
    now = time.time()
    out: list[Unread] = []
    for r in rows:
        if since is not None and r["last_ts"] < since:
            continue
        if idle_only and (r["state"] or "") == "live" and now - r["last_ts"] < IDLE_SECONDS:
            continue
        try:
            data = json.loads(r["data"] or "{}")
        except ValueError:
            data = {}
        label = str(data.get("name") or data.get("title") or r["sid"])
        out.append(Unread(r["sid"], int(r["last_id"]), float(r["last_ts"]), int(r["cur"]),
                          r["state"] or "", r["task_id"] or "", r["project_id"] or "", label,
                          str(data.get("prompt") or "")))
    return out


def _events_after(session_id: str, after: int) -> list[tuple[int, dict[str, Any]]]:
    rows = _conn().execute(
        "SELECT id, data FROM session_events WHERE session_id = ? AND id > ? ORDER BY id",
        (session_id, after),
    ).fetchall()
    out = []
    for r in rows:
        try:
            out.append((int(r["id"]), json.loads(r["data"])))
        except ValueError:
            continue
    return out


def _quote_is_from_user(quote: str, events: list[tuple[int, dict[str, Any]]],
                        first: int, last: int) -> bool:
    normalized = " ".join(scrub(quote).split()).casefold()
    if len(normalized) < 8:
        return False
    for event_id, event in events:
        if first <= event_id <= last and event.get("type") == "user":
            message = " ".join(scrub(str(event.get("message") or "")).split()).casefold()
            if normalized in message:
                return True
    return False


def _set_cursor(session_id: str, last_event: int) -> None:
    from agent_knots.memory.store import write_lock
    with write_lock:
        c = _conn()
        c.execute(
            "INSERT INTO memory_cursors (session_id, last_event, read_at) VALUES (?,?,?) "
            "ON CONFLICT(session_id) DO UPDATE SET last_event = excluded.last_event, "
            "read_at = excluded.read_at",
            (session_id, last_event, time.time()),
        )
        c.commit()


# ── a pass ───────────────────────────────────────────────────────────────

@dataclass
class Progress:
    running: bool = False
    kind: str = ""
    total: int = 0
    done: int = 0
    current: str = ""
    error: str = ""
    started_at: float = 0.0
    stop: threading.Event = field(default_factory=threading.Event)

    def to_dict(self) -> dict[str, Any]:
        return {"running": self.running, "kind": self.kind, "total": self.total, "done": self.done,
                "current": self.current, "error": self.error, "started_at": self.started_at}


progress = Progress()
_run_lock = threading.Lock()


def _store() -> MemoryStore:
    from agent_knots.storage import memory_store
    return memory_store()


def _state() -> dict[str, Any]:
    from agent_knots.storage.blobs import KEY_MEMORY_STATE, get_blob
    d = get_blob(KEY_MEMORY_STATE)
    return d if isinstance(d, dict) else {}


def _set_state(**changes: Any) -> None:
    from agent_knots.storage.blobs import KEY_MEMORY_STATE, set_blob
    d = _state()
    d.update(changes)
    set_blob(KEY_MEMORY_STATE, d)


def status(settings: MemorySettings | None = None) -> dict[str, Any]:
    settings = settings or load_settings()
    st = _state()
    since = st.get("auto_since")
    last = st.get("last_pass")
    every = settings.curator.every_hours * 3600
    unread = unread_sessions(idle_only=False)
    p = llm.provider_for(settings.curator.provider)
    return {
        "unread": len(unread),
        "unread_scheduled": sum(1 for u in unread if since is not None and u.last_ts >= since),
        "last_pass": last,
        "next_pass": (last or since or time.time()) + every if settings.curator.enabled else None,
        "model": p.model if p else "",
        "last_tidy": st.get("last_tidy"),
        "last_review": st.get("last_review"),
        "progress": progress.to_dict(),
    }


def run_pass(*, backfill: bool, settings: MemorySettings | None = None,
             store: MemoryStore | None = None, limit: int | None = None) -> dict[str, Any] | None:
    """Read unread sessions and save what's worth keeping. backfill: read
    every unread session (Read now), not only those since the scheduled
    curator started. Returns the activity entry, or None if another pass
    is running or there was nothing to read."""
    if not _run_lock.acquire(blocking=False):
        return None
    settings = settings or load_settings()
    store = store or _store()
    try:
        provider = llm.provider_for(settings.curator.provider)
        if provider is None:
            progress.error = "No chat model is set up for the curator. Add one in Settings → Models."
            return None
        st = _state()
        since = None if backfill else st.get("auto_since")
        todo = unread_sessions(since=since)
        if limit is not None:
            todo = todo[:limit]
        progress.running, progress.kind, progress.total, progress.done = True, (
            "backfill" if backfill else "scheduled"), len(todo), 0
        progress.error, progress.started_at = "", time.time()
        progress.stop.clear()
        judge = make_judge(provider)
        # Vectors missed while the endpoint was down, so the judge sees
        # every memory by meaning.
        try:
            from agent_knots.memory.search import embed_missing
            embed_missing(store, settings, 32, 500)
        except ModelError as exc:
            logger.info("curator: embeddings still down: %s", exc)
        items: list[dict[str, Any]] = []
        undo: list[dict] = []
        read = 0
        for u in todo:
            if progress.stop.is_set():
                break
            progress.current = u.label
            try:
                found, steps = _read_session(store, provider, judge, u, settings)
            except ModelError as exc:
                progress.error = str(exc)
                logger.warning("curator stopped: %s", exc)
                break
            items += found
            undo += steps
            read += 1
            progress.done = read
        _set_state(last_pass=time.time(), **({} if st.get("auto_since") else {"auto_since": time.time()}))
        if not read and not items:
            return None
        counts = {k: sum(1 for i in items if i["outcome"] == k)
                  for k in ("added", "updated", "repeat", "exception", "conflict", "replaced",
                            "per_workspace", "skipped")}
        parts = [f"{counts['added'] + counts['per_workspace']} added", f"{counts['updated']} updated",
                 f"{counts['repeat']} repeats", f"{counts['exception']} skipped as exceptions"]
        if counts["conflict"]:
            parts.append(f"{counts['conflict']} conflict{'s' if counts['conflict'] != 1 else ''} opened")
        if counts["replaced"]:
            parts.append(f"{counts['replaced']} replaced")
        if counts["skipped"]:
            parts.append(f"{counts['skipped']} skipped")
        settled = sum(1 for i in items if i.get("settled"))
        if settled:
            parts.append(f"{settled} conflict{'s' if settled != 1 else ''} settled")
        title = f"Read {read} session{'s' if read != 1 else ''}" + (" (Read now)" if backfill else "")
        detail = " · ".join(parts) + (f". Stopped: {progress.error}" if progress.error else "")
        aid = store.log_activity("curator", title, detail, items, undo)
        return {"id": aid, "title": title, "detail": detail}
    finally:
        progress.running = False
        progress.current = ""
        _run_lock.release()


def _read_session(store: MemoryStore, provider: ProviderConfig, judge: service.Judge, u: Unread,
                  settings: MemorySettings) -> tuple[list[dict], list[dict]]:
    events = _events_after(u.session_id, u.cursor)
    opening = u.prompt if u.cursor == 0 else ""
    stamps = {eid: float(e.get("timestamp") or u.last_ts) for eid, e in events}
    lines = [(eid, scrub(line)) for eid, line in transcript_lines(events, opening)]
    items: list[dict] = []
    undo: list[dict] = []
    parts = chunks(lines)
    last_read = u.cursor
    for first, last, text in parts[:MAX_CHUNKS]:
        if progress.stop.is_set():
            break
        day = time.strftime("%Y-%m-%d", time.localtime(stamps.get(first, u.last_ts)))
        for f in extract(provider, text, u.label, day, u.project_id):
            said_by_user = _quote_is_from_user(f["quote"], events, first, last)
            src = SourceIn(who="curator:user" if said_by_user else "curator",
                           session_id=u.session_id, task_id=u.task_id,
                           project_id=u.project_id, label=u.label, quote=f["quote"],
                           event_from=first, event_to=last)
            try:
                saved = service.save(
                    store, hint=f["hint"], summary=f["summary"], points=f["points"], kind=f["kind"],
                    scope=u.project_id if f["workspace"] else "", source=src, saved_by="curator",
                    settings=settings, judge=judge,
                    change=f["change"] if said_by_user else "",
                    said_by_user=said_by_user,
                    entities=f["entities"], relations=f["relations"],
                    when=stamps.get(last, u.last_ts),
                )
            except ValueError:
                continue
            undo += saved.undo
            items.append({"memory_id": saved.memory.id, "hint": saved.memory.hint,
                          "outcome": saved.outcome, "why": saved.why,
                          "other_id": saved.other.id if saved.other else "",
                          "session_id": u.session_id, "session": u.label,
                          "settled": [s for s in saved.settled if s["outcome"] != "progress"]})
        last_read = last
    if len(parts) <= MAX_CHUNKS and not progress.stop.is_set():
        last_read = max(last_read, events[-1][0] if events else u.cursor)
    if last_read > u.cursor:
        _set_cursor(u.session_id, last_read)
    return items, undo


def stop() -> bool:
    if not progress.running:
        return False
    progress.stop.set()
    return True


# ── task-approve summary ─────────────────────────────────────────────────

def summarize_task(task_id: str, *, settings: MemorySettings | None = None,
                   store: MemoryStore | None = None) -> dict[str, Any] | None:
    """Write a short lesson about an approved task. Returns the activity
    entry, or None when memory or a model isn't set up, or there's no
    transcript."""
    settings = settings or load_settings()
    if not settings.enabled:
        return None
    provider = llm.provider_for(settings.curator.provider)
    if provider is None:
        return None
    from agent_knots.storage import task_store
    task = task_store().get(task_id)
    if task is None:
        return None
    store = store or _store()
    rows = _conn().execute("SELECT id FROM sessions WHERE task_id = ? ORDER BY started_at",
                           (task_id,)).fetchall()
    lines: list[str] = []
    for r in rows:
        for _eid, e in _events_after(r["id"], 0):
            if line := render_event(e):
                lines.append(scrub(line))
    if not lines:
        return None
    text = "\n".join(lines)
    if len(text) > CHUNK_CHARS * 2:
        text = "(earlier part left out)\n" + text[-CHUNK_CHARS * 2:]
    head = f"Task: {task.title}\n{task.description}\n\nTranscript:\n"
    try:
        out = llm.chat_json(provider, SUMMARY_SYSTEM, head + text, max_tokens=800)
    except ModelError as exc:
        logger.warning("task summary failed for %s: %s", task_id, exc)
        return None
    hint = scrub(str(out.get("hint") or "")).strip()
    if not hint:
        return None
    pts = out.get("points") if isinstance(out.get("points"), list) else []
    src = SourceIn(who="curator", task_id=task.id, project_id=task.project, label=task.title,
                   quote="Written when the task was approved.")
    saved = service.save(
        store, hint=hint, summary=scrub(str(out.get("summary") or "")),
        points=[scrub(str(p)) for p in pts], kind="lesson", scope=task.project, source=src,
        saved_by="task_summary", settings=settings, judge=make_judge(provider),
    )
    item = {"memory_id": saved.memory.id, "hint": saved.memory.hint, "outcome": saved.outcome,
            "why": saved.why, "other_id": saved.other.id if saved.other else "", "session": task.title}
    aid = store.log_activity("task_summary", f"Task approved: {task.title}",
                             f"Lesson {saved.outcome}: {saved.memory.id}", [item], saved.undo)
    return {"id": aid, "memory_id": saved.memory.id, "outcome": saved.outcome}


async def summarize_task_soon(task_id: str) -> None:
    """Fire-and-forget from the review route: never blocks or fails an
    approval."""
    try:
        await asyncio.to_thread(summarize_task, task_id)
    except Exception:
        logger.exception("task summary failed for %s", task_id)


# ── schedule ─────────────────────────────────────────────────────────────

LOOP_SECONDS = 60


def due(settings: MemorySettings, now: float | None = None) -> bool:
    if not (settings.enabled and settings.curator.enabled):
        return False
    now = now or time.time()
    st = _state()
    if not st.get("auto_since"):
        _set_state(auto_since=now, last_pass=now)
        return False
    last = st.get("last_pass") or st["auto_since"]
    return now - last >= settings.curator.every_hours * 3600


async def curator_loop() -> None:
    """Started by the server: checks once a minute whether a scheduled
    pass, the nightly tidy or the weekly prompt review is due."""
    while True:
        try:
            settings = load_settings()
            if due(settings):
                await asyncio.to_thread(run_pass, backfill=False, settings=settings)
            from agent_knots.memory.upkeep import run_due
            await run_due()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("memory curator pass failed")
        await asyncio.sleep(LOOP_SECONDS)


async def run_soon(backfill: bool) -> bool:
    """Start a pass in the background (Read now). False if one is running."""
    global _background
    if progress.running:
        return False
    _background = asyncio.get_running_loop().create_task(asyncio.to_thread(run_pass, backfill=backfill))
    return True


_background: asyncio.Task | None = None
