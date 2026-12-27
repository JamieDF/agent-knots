"""Durable session state: a metadata row per session plus its event
transcript, both in state.db.

Before this, SessionManager kept sessions purely in memory. A session
only left a trace if someone explicitly stopped it (the wastebin
tombstone); a server restart, a crash, or simply never pressing Stop
lost the session and its whole transcript.

Two tables (see storage/schema.py):

- ``sessions``: one row per session, upserted when it starts, after each
  turn, and when it ends. ``state`` is 'live' until it ends.
- ``session_events``: every broadcast event, in order.

Writes go through SessionRecorder, which batches them on a background
thread with its own SQLite connection, so the event loop never waits on
disk. A session's broadcaster can emit dozens of events per tool call
(tool args stream in chunk by chunk), so per-event commits on the main
connection were not an option.

On startup, recover_interrupted() turns any session still marked 'live'
whose owning process is gone into an ended wastebin entry with reason
'interrupted', so it shows up in history with its full transcript.
"""

from __future__ import annotations

import base64
import json
import os
import queue
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_knots.storage.db import get_connection

LIVE = "live"
ENDED = "ended"
# A lead whose process went away: not ended, just waiting to be resumed
# (see session/lead.py). Leads are long-running conversations, not runs.
DORMANT = "dormant"


@dataclass
class _Event:
    session_id: str
    ts: float
    type: str
    data: str


@dataclass
class _Snapshot:
    session_id: str
    parent_id: str | None
    task_id: str | None
    project_id: str | None
    state: str
    started_at: float
    ended_at: float | None
    data: str


@dataclass
class _Messages:
    session_id: str
    data: str


@dataclass
class _Flush:
    done: threading.Event


class SessionRecorder:
    """Batches session snapshots and events into state.db off the event loop.

    record_*() never block and never raise: losing a history write must
    never break a running session. flush() blocks until everything queued
    before it is on disk (stop() uses it so a replay right after stopping
    sees the final events).
    """

    def __init__(
        self, db_path: Path, *, flush_interval: float = 0.25, max_batch: int = 500,
    ) -> None:
        self._db_path = Path(db_path)
        # Make sure the schema exists before the writer thread opens its
        # own connection.
        get_connection(self._db_path)
        self._flush_interval = flush_interval
        self._max_batch = max_batch
        self._queue: queue.Queue[Any] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._start_lock = threading.Lock()
        self._closed = False

    # ── public API ───────────────────────────────────────────────────────

    def record_event(self, session_id: str, event: dict[str, Any]) -> None:
        if self._closed:
            return
        try:
            self._queue.put_nowait(_Event(
                session_id=session_id,
                ts=float(event.get("timestamp") or time.time()),
                type=str(event.get("type", "")),
                data=json.dumps(event, default=str),
            ))
            self._ensure_thread()
        except Exception:
            pass

    def record_snapshot(
        self,
        session_id: str,
        meta: dict[str, Any],
        *,
        state: str = LIVE,
        ended_at: float | None = None,
    ) -> None:
        if self._closed:
            return
        try:
            self._queue.put_nowait(_Snapshot(
                session_id=session_id,
                parent_id=meta.get("parent_id"),
                task_id=meta.get("task_id"),
                project_id=meta.get("project_id"),
                state=state,
                started_at=float(meta.get("started_at") or time.time()),
                ended_at=ended_at,
                data=json.dumps(meta, default=str),
            ))
            self._ensure_thread()
        except Exception:
            pass

    def record_messages(self, session_id: str, messages: list[Any]) -> None:
        """Save the agent's conversation (replaces the previous copy)."""
        if self._closed:
            return
        try:
            self._queue.put_nowait(_Messages(session_id, json.dumps(messages, default=_encode)))
            self._ensure_thread()
        except Exception:
            pass

    def flush(self, timeout: float = 5.0) -> bool:
        """Block until everything queued so far is written. Returns False
        on timeout (or if the recorder is closed)."""
        if self._closed:
            return False
        marker = _Flush(threading.Event())
        self._queue.put(marker)
        self._ensure_thread()
        return marker.done.wait(timeout)

    def close(self) -> None:
        if self._closed:
            return
        self.flush()
        self._closed = True
        self._queue.put(None)
        if self._thread is not None:
            self._thread.join(timeout=5.0)

    # ── writer thread ────────────────────────────────────────────────────

    def _ensure_thread(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        with self._start_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._run, name="agent-knots-session-recorder", daemon=True,
            )
            self._thread.start()

    def _run(self) -> None:
        conn = sqlite3.connect(str(self._db_path), timeout=10.0)
        conn.execute("PRAGMA busy_timeout=10000")
        try:
            while True:
                try:
                    first = self._queue.get(timeout=self._flush_interval)
                except queue.Empty:
                    continue
                if first is None:
                    return
                batch = [first]
                deadline = time.monotonic() + self._flush_interval
                while len(batch) < self._max_batch:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or isinstance(batch[-1], _Flush):
                        break
                    try:
                        item = self._queue.get(timeout=remaining)
                    except queue.Empty:
                        break
                    if item is None:
                        self._write(conn, batch)
                        return
                    batch.append(item)
                self._write(conn, batch)
        finally:
            conn.close()

    @staticmethod
    def _write(conn: sqlite3.Connection, batch: list[Any]) -> None:
        events = [b for b in batch if isinstance(b, _Event)]
        snaps = [b for b in batch if isinstance(b, _Snapshot)]
        convs = [b for b in batch if isinstance(b, _Messages)]
        flushes = [b for b in batch if isinstance(b, _Flush)]
        try:
            with conn:
                if events:
                    conn.executemany(
                        "INSERT INTO session_events (session_id, ts, type, data) "
                        "VALUES (?, ?, ?, ?)",
                        [(e.session_id, e.ts, e.type, e.data) for e in events],
                    )
                now = time.time()
                for s in snaps:
                    conn.execute(
                        """
                        INSERT INTO sessions
                            (id, parent_id, task_id, project_id, state,
                             started_at, updated_at, ended_at, data)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET
                            parent_id = excluded.parent_id,
                            task_id = excluded.task_id,
                            project_id = excluded.project_id,
                            state = excluded.state,
                            updated_at = excluded.updated_at,
                            ended_at = excluded.ended_at,
                            data = excluded.data
                        """,
                        (s.session_id, s.parent_id, s.task_id, s.project_id, s.state,
                         s.started_at, now, s.ended_at, s.data),
                    )
                for m in convs:
                    conn.execute(
                        """
                        INSERT INTO session_messages (session_id, updated_at, data)
                        VALUES (?, ?, ?)
                        ON CONFLICT(session_id) DO UPDATE SET
                            updated_at = excluded.updated_at, data = excluded.data
                        """,
                        (m.session_id, now, m.data),
                    )
        except Exception:
            # Never let a bad write kill the writer thread.
            pass
        finally:
            for f in flushes:
                f.done.set()


# ── reads (main connection) ──────────────────────────────────────────────


def get_events(db_path: Path, session_id: str) -> list[dict[str, Any]]:
    """A session's full transcript, oldest first."""
    conn = get_connection(db_path)
    rows = conn.execute(
        "SELECT data FROM session_events WHERE session_id = ? ORDER BY id",
        (session_id,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for (raw,) in rows:
        try:
            out.append(json.loads(raw))
        except Exception:
            continue
    return out


def get_session_row(db_path: Path, session_id: str) -> dict[str, Any] | None:
    conn = get_connection(db_path)
    row = conn.execute(
        "SELECT id, parent_id, task_id, project_id, state, started_at, updated_at, ended_at, data "
        "FROM sessions WHERE id = ?",
        (session_id,),
    ).fetchone()
    return _row_to_dict(row) if row else None


_BYTES_KEY = "__agent_knots_bytes__"


def _encode(value: Any) -> Any:
    """JSON fallback for agent messages. Image and document blocks carry
    raw bytes; keep them as base64 so a resumed conversation gets bytes
    back, not the str() of them."""
    if isinstance(value, (bytes, bytearray)):
        return {_BYTES_KEY: base64.b64encode(bytes(value)).decode("ascii")}
    return str(value)


def _decode(obj: dict[str, Any]) -> Any:
    if len(obj) == 1 and _BYTES_KEY in obj:
        return base64.b64decode(obj[_BYTES_KEY])
    return obj


def get_messages(db_path: Path, session_id: str) -> list[Any] | None:
    """The agent conversation saved for a session, or None."""
    conn = get_connection(db_path)
    row = conn.execute(
        "SELECT data FROM session_messages WHERE session_id = ?", (session_id,),
    ).fetchone()
    if row is None:
        return None
    try:
        data = json.loads(row[0], object_hook=_decode)
    except Exception:
        return None
    return data if isinstance(data, list) else None


def find_lead(db_path: Path, project_id: str | None) -> dict[str, Any] | None:
    """The most recent resumable lead for a workspace (None = global)."""
    conn = get_connection(db_path)
    rows = conn.execute(
        "SELECT id, parent_id, task_id, project_id, state, started_at, updated_at, ended_at, data "
        "FROM sessions WHERE state = ? ORDER BY updated_at DESC",
        (DORMANT,),
    ).fetchall()
    for row in rows:
        rec = _row_to_dict(row)
        same_scope = (rec.get("project_id") or None) == (project_id or None)
        if rec["data"].get("role") == "lead" and same_scope:
            return rec
    return None


def list_leads(db_path: Path) -> list[dict[str, Any]]:
    """Every lead that isn't ended (live or dormant), newest first."""
    conn = get_connection(db_path)
    rows = conn.execute(
        "SELECT id, parent_id, task_id, project_id, state, started_at, updated_at, ended_at, data "
        "FROM sessions WHERE state IN (?, ?) ORDER BY updated_at DESC",
        (LIVE, DORMANT),
    ).fetchall()
    return [r for r in (_row_to_dict(x) for x in rows) if r["data"].get("role") == "lead"]


def _session_preview(conn: sqlite3.Connection, session_id: str) -> tuple[str, int]:
    """Return (first user message preview, user+assistant message count)
    for a persisted session."""
    rows = conn.execute(
        "SELECT type, data FROM session_events WHERE session_id = ? AND type IN ('user', 'message') ORDER BY id",
        (session_id,),
    ).fetchall()
    title = ""
    count = 0
    for evt_type, raw in rows:
        try:
            payload = json.loads(raw)
        except Exception:
            continue
        msg = str(payload.get("message") or "").strip()
        if not msg:
            continue
        count += 1
        if not title and evt_type == "user":
            # Ignore internal subagent-report injections when picking a title.
            extra = payload.get("data")
            if isinstance(extra, dict) and extra.get("source"):
                continue
            first_line = " ".join(msg.splitlines()).strip()
            title = first_line[:72] + ("…" if len(first_line) > 72 else "")
    return title, count


def list_lead_sessions(
    db_path: Path, project_id: str | None = None, *, filter_scope: bool = True,
) -> list[dict[str, Any]]:
    """All lead sessions (live, dormant, and previously ended) for a scope,
    newest updated first, annotated with a first-message title preview and
    message count so the user can switch between and resume them."""
    conn = get_connection(db_path)
    rows = conn.execute(
        "SELECT id, parent_id, task_id, project_id, state, started_at, updated_at, ended_at, data "
        "FROM sessions ORDER BY updated_at DESC",
    ).fetchall()
    out: list[dict[str, Any]] = []
    want = project_id or None
    for row in rows:
        rec = _row_to_dict(row)
        if rec["data"].get("role") != "lead":
            continue
        if filter_scope and (rec.get("project_id") or None) != want:
            continue
        title, msg_count = _session_preview(conn, rec["id"])
        rec["title"] = title
        rec["message_count"] = msg_count
        out.append(rec)
    return out


def delete_session(db_path: Path, session_id: str) -> None:
    conn = get_connection(db_path)
    conn.execute("DELETE FROM session_messages WHERE session_id = ?", (session_id,))
    conn.execute("DELETE FROM session_events WHERE session_id = ?", (session_id,))
    conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
    conn.commit()


def _row_to_dict(row: Any) -> dict[str, Any]:
    d = dict(row)
    try:
        d["data"] = json.loads(d.get("data") or "{}")
    except Exception:
        d["data"] = {}
    return d


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


# ── startup recovery ─────────────────────────────────────────────────────


def _make_dormant(conn: sqlite3.Connection, session_id: str) -> None:
    """A lead outlives the process: note the restart in its transcript
    and leave it to be resumed (no wastebin entry, nothing ended)."""
    from agent_knots.events import Event, EventType, serialize_event

    note = serialize_event(Event(
        type=EventType.STATE_CHANGE, session_id=session_id,
        message="agent-knots restarted. Picking up where we left off.",
        data={"reason": "resumed"},
    ))
    try:
        conn.execute(
            "INSERT INTO session_events (session_id, ts, type, data) VALUES (?, ?, ?, ?)",
            (session_id, note["timestamp"], "state_change", json.dumps(note, default=str)),
        )
        conn.execute(
            "UPDATE sessions SET state = ?, updated_at = ? WHERE id = ?",
            (DORMANT, time.time(), session_id),
        )
        conn.commit()
    except Exception:
        conn.rollback()


def _left_uncommitted(working_dir: str, branch: str | None) -> bool:
    """True if the repo is still on the session's branch with uncommitted
    changes (agent work waits uncommitted for Review to approve it)."""
    if not working_dir or not branch:
        return False
    try:
        from agent_knots.gitutil import current_branch, is_dirty, is_repo

        repo = Path(working_dir)
        return is_repo(repo) and current_branch(repo) == branch and is_dirty(repo)
    except Exception:
        return False


def recover_interrupted(db_path: Path) -> list[str]:
    """Mark sessions left 'live' by a process that's gone as ended, and
    give each a wastebin entry (reason 'interrupted') so it shows up in
    history with its transcript. Returns the recovered session ids.

    A row whose recorded pid is still running belongs to another live
    agent-knots process (e.g. a CLI session) and is left alone.
    """
    from agent_knots.events import Event, EventType, serialize_event
    from agent_knots.storage import task_store, wastebin_store
    from agent_knots.wastebin import WastebinEntry

    conn = get_connection(db_path)
    rows = conn.execute(
        "SELECT id, parent_id, task_id, project_id, state, started_at, updated_at, ended_at, data "
        "FROM sessions WHERE state = ?",
        (LIVE,),
    ).fetchall()

    recovered: list[str] = []
    me = os.getpid()
    for row in rows:
        rec = _row_to_dict(row)
        meta = rec["data"]
        pid = int(meta.get("pid") or 0)
        if pid and pid != me and _pid_alive(pid):
            continue

        session_id = rec["id"]
        if meta.get("role") == "lead":
            _make_dormant(conn, session_id)
            recovered.append(session_id)
            continue
        last = conn.execute(
            "SELECT MAX(ts) FROM session_events WHERE session_id = ?", (session_id,),
        ).fetchone()
        ended_at = float(last[0]) if last and last[0] else float(rec["updated_at"])

        branch = meta.get("branch")
        uncommitted = _left_uncommitted(meta.get("working_dir", ""), branch)
        message = "agent-knots stopped while this session was live, so it was ended."
        if branch and uncommitted:
            message += f" It left uncommitted changes on branch {branch}, ready to review."
        elif branch:
            message += f" Its branch {branch} is kept."
        ended_event = serialize_event(Event(
            type=EventType.ENDED, session_id=session_id, message=message,
            data={"reason": "interrupted", "branch": branch, "uncommitted": uncommitted},
        ))
        ended_event["timestamp"] = ended_at

        task_title = ""
        if rec.get("task_id"):
            try:
                task = task_store().get(rec["task_id"])
                task_title = task.title if task else ""
            except Exception:
                task_title = ""

        try:
            conn.execute(
                "INSERT INTO session_events (session_id, ts, type, data) VALUES (?, ?, ?, ?)",
                (session_id, ended_at, "ended", json.dumps(ended_event, default=str)),
            )
            meta_out = dict(meta)
            conn.execute(
                "UPDATE sessions SET state = ?, ended_at = ?, updated_at = ?, data = ? "
                "WHERE id = ?",
                (ENDED, ended_at, time.time(), json.dumps(meta_out, default=str), session_id),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            continue

        try:
            if wastebin_store().get(session_id) is None:
                wastebin_store().add(WastebinEntry(
                    session_id=session_id,
                    name=meta.get("name", ""),
                    task_id=rec.get("task_id"),
                    task_title=task_title,
                    project_id=rec.get("project_id"),
                    branch=branch,
                    branch_base=meta.get("branch_base", ""),
                    working_dir=meta.get("working_dir", ""),
                    is_auto_workdir=bool(meta.get("is_auto_workdir", False)),
                    role=meta.get("role", ""),
                    advisory=bool(meta.get("advisory", False)),
                    mode=meta.get("mode", ""),
                    model=meta.get("model", ""),
                    tokens_used=int(meta.get("tokens_used", 0) or 0),
                    started_at=float(meta.get("started_at", 0.0) or 0.0),
                    stopped_at=ended_at,
                    ended_reason="interrupted",
                ))
        except Exception:
            pass
        recovered.append(session_id)
    return recovered
