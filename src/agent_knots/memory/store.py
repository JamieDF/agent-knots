"""The memory store: memories, their versions, sources and uses, in state.db.

A memory is a one-line hint, a short summary and a few key points; never
a transcript. Its sources are the audit trail (where it was first seen,
then each session that backed it up). Its versions are every text it has
had, so a change can be undone. Its uses record each time it was hinted
to a session or opened by one, which is how we tell whether memory helps.
"""

from __future__ import annotations

import json
import re
import time
from array import array
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from agent_knots.memory.models import from_blob, to_blob
from agent_knots.storage.db import get_connection
from agent_knots.storage.db import lock as db_lock

KINDS = ("preference", "fact", "howto", "lesson")
STATES = ("active", "held", "conflict", "superseded", "archived")
# States whose memories agents can be given.
IN_USE = ("active", "conflict")
MAX_HINT = 200
MAX_SUMMARY = 1000
MAX_POINTS = 5
MAX_POINT = 200
# Sources kept per memory besides the first: the latest this many.
KEEP_SOURCES = 20

# Every write to the memory tables holds this, including graph.py's and
# the curator's cursor writes: SQLite gets one writer at a time.
# This is the connection's lock, shared with every other store.
write_lock = db_lock


@dataclass
class SourceIn:
    """Where a memory, update or repeat came from."""
    # "you", "curator", "curator:user" (the user said it in a session and
    # the curator picked it up) or "agent:<name>"
    who: str = ""
    session_id: str = ""
    task_id: str = ""
    project_id: str = ""
    label: str = ""        # e.g. the task title or session name
    quote: str = ""
    event_from: int | None = None
    event_to: int | None = None


@dataclass
class Source(SourceIn):
    id: int = 0
    memory_id: str = ""
    ts: float = 0.0
    kind: str = "first"    # "first", "support", "echo" or "update"


@dataclass
class Memory:
    id: str
    seq: int
    hint: str
    summary: str = ""
    points: list[str] = field(default_factory=list)
    kind: str = "fact"
    scope: str = ""
    state: str = "active"
    approved: bool = False
    pinned: bool = False
    confidence: float = 0.5
    evidence: int = 1
    hinted: int = 0
    opened: int = 0
    last_used: float | None = None
    created_at: float = 0.0
    updated_at: float = 0.0
    valid_from: float = 0.0
    superseded_at: float | None = None
    superseded_by: str | None = None
    reason: str = ""
    embed_model: str = ""
    has_embedding: bool = False

    @property
    def in_use(self) -> bool:
        return self.state in IN_USE

    def text(self) -> str:
        """The full text, as recall_memory shows it and search embeds it."""
        parts = [self.hint]
        if self.summary:
            parts.append(self.summary)
        parts.extend(f"- {p}" for p in self.points)
        return "\n".join(parts)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["in_use"] = self.in_use
        return d


@dataclass
class Conflict:
    """An unclear contradiction waiting to settle. seen: the later sessions
    the new way showed up in, as {"session_id", "day"}."""
    id: int
    old_id: str
    new_id: str
    opened_at: float
    needed: int
    seen: list[dict[str, str]] = field(default_factory=list)
    state: str = "open"
    outcome: str = ""
    settled_at: float | None = None

    def days_seen(self) -> int:
        return len({s.get("day") for s in self.seen})

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["days_seen"] = self.days_seen()
        return d


@dataclass
class Version:
    id: int
    memory_id: str
    ts: float
    how: str
    hint: str
    summary: str
    points: list[str]
    kind: str
    scope: str


def clean_text(hint: str, summary: str, points: list[str] | None) -> tuple[str, str, list[str]]:
    hint = " ".join(str(hint or "").split())[:MAX_HINT]
    summary = str(summary or "").strip()[:MAX_SUMMARY]
    pts = [" ".join(str(p).split())[:MAX_POINT] for p in (points or []) if str(p).strip()]
    return hint, summary, pts[:MAX_POINTS]


def fts_query(text: str) -> str:
    """Turn free text into a safe FTS5 query: any of its words."""
    words = re.findall(r"[\w][\w'-]*", text.lower())
    stop = {"the", "a", "an", "and", "or", "to", "of", "in", "on", "for", "is", "it", "do",
            "i", "we", "how", "what", "with", "this", "that", "be", "are", "my", "our"}
    words = [w.replace('"', "") for w in words if w not in stop and len(w) > 1]
    return " OR ".join(f'"{w}"' for w in dict.fromkeys(words))


class MemoryStore:
    def __init__(self, db_path: Path) -> None:
        self._db_path = Path(db_path)
        # id -> (vector, scope, state); rebuilt after any write that could
        # change it. Search scans this in memory.
        self._vectors: dict[str, tuple[array, str, str]] | None = None

    @property
    def _conn(self):
        return get_connection(self._db_path)

    # ── reading ──────────────────────────────────────────────────────────

    @staticmethod
    def _row(r: Any) -> Memory:
        return Memory(
            id=r["id"], seq=r["seq"], hint=r["hint"], summary=r["summary"],
            points=json.loads(r["points"] or "[]"), kind=r["kind"], scope=r["scope"],
            state=r["state"], approved=bool(r["approved"]), pinned=bool(r["pinned"]),
            confidence=r["confidence"], evidence=r["evidence"], hinted=r["hinted"],
            opened=r["opened"], last_used=r["last_used"], created_at=r["created_at"],
            updated_at=r["updated_at"], valid_from=r["valid_from"],
            superseded_at=r["superseded_at"], superseded_by=r["superseded_by"],
            reason=r["reason"], embed_model=r["embed_model"],
            has_embedding=r["embedding"] is not None,
        )

    def get(self, memory_id: str) -> Memory | None:
        r = self._conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        return self._row(r) if r else None

    def get_many(self, ids: list[str]) -> dict[str, Memory]:
        if not ids:
            return {}
        marks = ",".join("?" * len(ids))
        rows = self._conn.execute(f"SELECT * FROM memories WHERE id IN ({marks})", ids).fetchall()
        return {r["id"]: self._row(r) for r in rows}

    def list(
        self, *, states: tuple[str, ...] | None = None, kind: str = "", workspace: str | None = None,
        approved: bool | None = None, sort: str = "used", limit: int = 100, offset: int = 0,
    ) -> tuple[list[Memory], int]:
        """Memories matching the filters, and how many match in all.
        workspace: None = all; "" = only the everywhere ones; an id = that
        workspace's plus the everywhere ones."""
        where, args = [], []
        if states:
            where.append(f"state IN ({','.join('?' * len(states))})")
            args.extend(states)
        if kind:
            where.append("kind = ?")
            args.append(kind)
        if workspace is not None:
            where.append("(scope = '' OR scope = ?)")
            args.append(workspace)
        if approved is not None:
            where.append("approved = ?")
            args.append(int(approved))
        clause = ("WHERE " + " AND ".join(where)) if where else ""
        order = {
            "used": "pinned DESC, opened DESC, hinted DESC, updated_at DESC",
            "new": "created_at DESC",
            "updated": "updated_at DESC",
            "confidence": "confidence DESC, evidence DESC",
            "unused": "opened ASC, hinted DESC",
        }.get(sort, "updated_at DESC")
        total = self._conn.execute(f"SELECT COUNT(*) FROM memories {clause}", args).fetchone()[0]
        rows = self._conn.execute(
            f"SELECT * FROM memories {clause} ORDER BY {order} LIMIT ? OFFSET ?",
            [*args, limit, offset],
        ).fetchall()
        return [self._row(r) for r in rows], int(total)

    def counts(self) -> dict[str, int]:
        c = self._conn
        one = lambda sql: int(c.execute(sql).fetchone()[0])  # noqa: E731
        return {
            "total": one("SELECT COUNT(*) FROM memories WHERE state != 'superseded'"),
            "in_use": one("SELECT COUNT(*) FROM memories WHERE state IN ('active','conflict')"),
            "unapproved": one("SELECT COUNT(*) FROM memories WHERE approved = 0 "
                              "AND state IN ('active','held','conflict')"),
            "held": one("SELECT COUNT(*) FROM memories WHERE state = 'held'"),
            "conflicts": one("SELECT COUNT(*) FROM memories WHERE state = 'conflict'"),
            "archived": one("SELECT COUNT(*) FROM memories WHERE state = 'archived'"),
        }

    def keyword_search(self, query: str, limit: int = 30) -> list[str]:
        """Memory ids whose text matches any word of query, best first."""
        q = fts_query(query)
        if not q:
            return []
        try:
            rows = self._conn.execute(
                "SELECT memory_id FROM memory_fts WHERE memory_fts MATCH ? "
                "ORDER BY bm25(memory_fts, 0, 4.0, 1.0, 1.0) LIMIT ?",
                (q, limit),
            ).fetchall()
        except Exception:
            return []
        return [r[0] for r in rows]

    def vectors(self) -> dict[str, tuple[array, str, str]]:
        """id -> (normalised vector, scope, state) for every embedded memory."""
        if self._vectors is None:
            rows = self._conn.execute(
                "SELECT id, embedding, scope, state FROM memories WHERE embedding IS NOT NULL"
            ).fetchall()
            self._vectors = {
                r["id"]: (vec, r["scope"], r["state"])
                for r in rows if (vec := from_blob(r["embedding"])) is not None
            }
        return self._vectors

    def missing_embeddings(self, model: str, limit: int = 200) -> list[Memory]:
        """Memories with no vector, or one from a different model."""
        rows = self._conn.execute(
            "SELECT * FROM memories WHERE state != 'superseded' "
            "AND (embedding IS NULL OR embed_model != ?) LIMIT ?",
            (model, limit),
        ).fetchall()
        return [self._row(r) for r in rows]

    def versions(self, memory_id: str) -> list[Version]:
        """Newest first; the first entry is the current text."""
        rows = self._conn.execute(
            "SELECT * FROM memory_versions WHERE memory_id = ? ORDER BY id DESC", (memory_id,)
        ).fetchall()
        out = []
        for r in rows:
            d = json.loads(r["data"])
            out.append(Version(id=r["id"], memory_id=memory_id, ts=r["ts"], how=r["how"],
                               hint=d.get("hint", ""), summary=d.get("summary", ""),
                               points=d.get("points", []), kind=d.get("kind", "fact"),
                               scope=d.get("scope", "")))
        return out

    def sources(self, memory_id: str) -> list[Source]:
        """The first source, then the rest newest first."""
        rows = self._conn.execute(
            "SELECT * FROM memory_sources WHERE memory_id = ? "
            "ORDER BY (kind = 'first') DESC, id DESC", (memory_id,)
        ).fetchall()
        return [Source(id=r["id"], memory_id=memory_id, ts=r["ts"], kind=r["kind"], who=r["who"],
                       session_id=r["session_id"], task_id=r["task_id"],
                       project_id=r["project_id"], label=r["label"], quote=r["quote"],
                       event_from=r["event_from"], event_to=r["event_to"]) for r in rows]

    def has_source_session(self, memory_id: str, session_id: str) -> bool:
        if not session_id:
            return False
        r = self._conn.execute(
            "SELECT 1 FROM memory_sources WHERE memory_id = ? AND session_id = ? LIMIT 1",
            (memory_id, session_id),
        ).fetchone()
        return r is not None

    def was_shown(self, memory_id: str, session_id: str) -> bool:
        """Whether the session, or the lead that started it, was shown this
        memory (hinted, found by a search, or opened). What it then says
        about it is an echo, not fresh evidence."""
        if not session_id:
            return False
        # A lead's hint reaches its workers through their briefs: a worker
        # repeating what its lead (or the lead's lead) was shown is an echo too.
        ids = [session_id]
        for _ in range(3):
            row = self._conn.execute("SELECT parent_id FROM sessions WHERE id = ?",
                                     (ids[-1],)).fetchone()
            if not row or not row[0] or row[0] in ids:
                break
            ids.append(row[0])
        marks = ",".join("?" * len(ids))
        r = self._conn.execute(
            f"SELECT 1 FROM memory_uses WHERE memory_id = ? AND session_id IN ({marks}) LIMIT 1",
            (memory_id, *ids),
        ).fetchone()
        return r is not None

    def first_sources(self, memory_ids: list[str]) -> dict[str, Source]:
        """The source associated with each memory's current wording."""
        if not memory_ids:
            return {}
        marks = ",".join("?" * len(memory_ids))
        rows = self._conn.execute(
            f"SELECT * FROM memory_sources WHERE kind = 'first' AND memory_id IN ({marks}) "
            "ORDER BY id", list(memory_ids),
        ).fetchall()
        out: dict[str, Source] = {}
        for r in rows:
            out.setdefault(r["memory_id"], Source(
                id=r["id"], memory_id=r["memory_id"], ts=r["ts"], kind=r["kind"], who=r["who"],
                session_id=r["session_id"], task_id=r["task_id"], project_id=r["project_id"],
                label=r["label"], quote=r["quote"], event_from=r["event_from"],
                event_to=r["event_to"]))
        return out

    def uses(self, memory_id: str, limit: int = 30) -> list[dict[str, Any]]:
        """Sessions it was hinted to or opened in, newest first, one row each."""
        rows = self._conn.execute(
            "SELECT session_id, MAX(ts) AS ts, "
            "SUM(how = 'hinted') AS hinted, SUM(how = 'opened') AS opened "
            "FROM memory_uses WHERE memory_id = ? AND how IN ('hinted', 'opened') "
            "GROUP BY session_id ORDER BY ts DESC LIMIT ?",
            (memory_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def usage_since(self, since: float) -> dict[str, int]:
        r = self._conn.execute(
            "SELECT SUM(how = 'hinted'), SUM(how = 'opened') FROM memory_uses WHERE ts >= ?",
            (since,),
        ).fetchone()
        return {"hinted": int(r[0] or 0), "opened": int(r[1] or 0)}

    # ── writing ──────────────────────────────────────────────────────────

    def _next_id(self) -> tuple[str, int]:
        r = self._conn.execute("SELECT COALESCE(MAX(seq), 0) FROM memories").fetchone()
        seq = int(r[0]) + 1
        return f"m-{seq}", seq

    def _snapshot(self, m: Memory) -> str:
        return json.dumps({"hint": m.hint, "summary": m.summary, "points": m.points,
                           "kind": m.kind, "scope": m.scope})

    def _fts_put(self, m: Memory) -> None:
        self._conn.execute("DELETE FROM memory_fts WHERE memory_id = ?", (m.id,))
        self._conn.execute(
            "INSERT INTO memory_fts (memory_id, hint, summary, points) VALUES (?, ?, ?, ?)",
            (m.id, m.hint, m.summary, " ".join(m.points)),
        )

    def _add_source(self, memory_id: str, src: SourceIn, kind: str, now: float) -> None:
        self._conn.execute(
            "INSERT INTO memory_sources (memory_id, ts, kind, who, session_id, task_id, "
            "project_id, label, quote, event_from, event_to) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (memory_id, now, kind, src.who, src.session_id, src.task_id, src.project_id,
             src.label[:200], src.quote[:300], src.event_from, src.event_to),
        )
        # Keep the first source and the latest KEEP_SOURCES others.
        self._conn.execute(
            "DELETE FROM memory_sources WHERE memory_id = ? AND kind != 'first' AND id NOT IN "
            "(SELECT id FROM memory_sources WHERE memory_id = ? AND kind != 'first' "
            "ORDER BY id DESC LIMIT ?)",
            (memory_id, memory_id, KEEP_SOURCES),
        )

    def create(
        self, hint: str, summary: str = "", points: list[str] | None = None, *,
        kind: str = "fact", scope: str = "", state: str = "active", approved: bool = False,
        confidence: float = 0.5, source: SourceIn | None = None,
        embedding: list[float] | None = None, embed_model: str = "",
    ) -> Memory:
        hint, summary, pts = clean_text(hint, summary, points)
        if not hint:
            raise ValueError("A memory needs a hint")
        kind = kind if kind in KINDS else "fact"
        state = state if state in STATES else "active"
        now = time.time()
        with write_lock:
            mid, seq = self._next_id()
            self._conn.execute(
                "INSERT INTO memories (id, seq, hint, summary, points, kind, scope, state, approved, "
                "confidence, created_at, updated_at, valid_from, embedding, embed_model) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, seq, hint, summary, json.dumps(pts), kind, scope, state, int(approved),
                 max(0.0, min(1.0, confidence)), now, now, now,
                 to_blob(embedding) if embedding else None, embed_model if embedding else ""),
            )
            m = self.get(mid)
            assert m is not None
            self._conn.execute(
                "INSERT INTO memory_versions (memory_id, ts, how, data) VALUES (?,?,?,?)",
                (mid, now, "created", self._snapshot(m)),
            )
            if source is not None:
                self._add_source(mid, source, "first", now)
            self._fts_put(m)
            self._conn.commit()
            self._vectors = None
        return m

    def update_text(
        self, memory_id: str, *, hint: str | None = None, summary: str | None = None,
        points: list[str] | None = None, kind: str | None = None, scope: str | None = None,
        how: str = "edit", embedding: list[float] | None = None, embed_model: str = "",
        approved: bool | None = None, state: str | None = None, reason: str | None = None,
    ) -> Memory:
        """Change a memory's text, kind, scope or review status as a new version."""
        m = self.get(memory_id)
        if m is None:
            raise LookupError(memory_id)
        new_hint, new_summary, new_points = clean_text(
            m.hint if hint is None else hint,
            m.summary if summary is None else summary,
            m.points if points is None else points,
        )
        if not new_hint:
            raise ValueError("A memory needs a hint")
        new_kind = kind if kind in KINDS else m.kind
        new_scope = m.scope if scope is None else scope
        new_approved = m.approved if approved is None else approved
        new_state = m.state if state is None else state if state in STATES else m.state
        new_reason = m.reason if reason is None else reason
        text_changed = (new_hint, new_summary, new_points) != (m.hint, m.summary, m.points)
        if (not text_changed and (new_kind, new_scope, new_approved, new_state, new_reason)
                == (m.kind, m.scope, m.approved, m.state, m.reason)):
            return m
        now = time.time()
        with write_lock:
            self._conn.execute(
                "UPDATE memories SET hint=?, summary=?, points=?, kind=?, scope=?, approved=?, "
                "state=?, reason=?, updated_at=? WHERE id=?",
                (new_hint, new_summary, json.dumps(new_points), new_kind, new_scope,
                 int(new_approved), new_state, new_reason, now, memory_id),
            )
            if new_state != m.state:
                self._graph_follow(memory_id, new_state, now)
            if text_changed:
                # The old vector no longer matches the text; a new one (or
                # the background fill) replaces it.
                self._conn.execute(
                    "UPDATE memories SET embedding=?, embed_model=? WHERE id=?",
                    (to_blob(embedding) if embedding else None,
                     embed_model if embedding else "", memory_id),
                )
            m2 = self.get(memory_id)
            assert m2 is not None
            self._conn.execute(
                "INSERT INTO memory_versions (memory_id, ts, how, data) VALUES (?,?,?,?)",
                (memory_id, now, how, self._snapshot(m2)),
            )
            self._fts_put(m2)
            self._conn.commit()
            self._vectors = None
        return m2

    def update_first_source(self, memory_id: str, source: SourceIn) -> list[dict[str, Any]]:
        """Record who supplied the current wording while retaining prior provenance."""
        now = time.time()
        snapshots: dict[int, dict[str, Any]] = {}
        with write_lock:
            first = self._conn.execute(
                "SELECT * FROM memory_sources WHERE memory_id = ? AND kind = 'first'",
                (memory_id,),
            ).fetchone()
            if first is not None:
                snapshots[int(first["id"])] = dict(first)
                self._conn.execute(
                    "UPDATE memory_sources SET kind = 'update' WHERE id = ?", (first["id"],))
            current = None
            if source.session_id:
                current = self._conn.execute(
                    "SELECT * FROM memory_sources WHERE memory_id = ? AND session_id = ? "
                    "ORDER BY id DESC LIMIT 1",
                    (memory_id, source.session_id),
                ).fetchone()
            if current is None:
                self._add_source(memory_id, source, "first", now)
                inserted = self._conn.execute(
                    "SELECT * FROM memory_sources WHERE memory_id = ? AND kind = 'first' "
                    "ORDER BY id DESC LIMIT 1",
                    (memory_id,),
                ).fetchone()
                if inserted is not None:
                    snapshots[int(inserted["id"])] = {"id": int(inserted["id"]), "created": True}
            else:
                snapshots.setdefault(int(current["id"]), dict(current))
                self._conn.execute(
                    "UPDATE memory_sources SET ts=?, kind='first', who=?, task_id=?, project_id=?, "
                    "label=?, quote=?, event_from=?, event_to=? WHERE id=?",
                    (now, source.who, source.task_id, source.project_id, source.label[:200],
                     source.quote[:300], source.event_from, source.event_to, current["id"]),
                )
            self._conn.commit()
        return list(snapshots.values())

    def restore_sources(self, snapshots: list[dict[str, Any]]) -> None:
        """Restore source rows changed by a memory edit, leaving other evidence intact."""
        columns = ("memory_id", "ts", "kind", "who", "session_id", "task_id", "project_id",
                   "label", "quote", "event_from", "event_to")
        with write_lock:
            for source in snapshots:
                source_id = source.get("id")
                if source.get("created"):
                    self._conn.execute("DELETE FROM memory_sources WHERE id = ?", (source_id,))
                    continue
                self._conn.execute(
                    "UPDATE memory_sources SET " + ", ".join(f"{col} = ?" for col in columns)
                    + " WHERE id = ?",
                    [source.get(col) for col in columns] + [source_id],
                )
            self._conn.commit()

    def restore(self, memory_id: str, version_id: int) -> Memory:
        v = next((v for v in self.versions(memory_id) if v.id == version_id), None)
        if v is None:
            raise LookupError(version_id)
        return self.update_text(memory_id, hint=v.hint, summary=v.summary, points=v.points,
                                kind=v.kind, scope=v.scope, how="restore")

    def _set(self, memory_id: str, **fields: Any) -> Memory:
        if self.get(memory_id) is None:
            raise LookupError(memory_id)
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{k} = ?" for k in fields)
        with write_lock:
            self._conn.execute(f"UPDATE memories SET {cols} WHERE id = ?",
                               [*fields.values(), memory_id])
            if "state" in fields:
                self._graph_follow(memory_id, fields["state"], fields["updated_at"])
            self._conn.commit()
            self._vectors = None
        m = self.get(memory_id)
        assert m is not None
        return m

    def _graph_follow(self, memory_id: str, state: str, now: float) -> None:
        """Keep the knowledge graph's edges in step with the memory behind
        them: ended when it's no longer true, contested while in conflict."""
        if state == "superseded":
            self._conn.execute("UPDATE edges SET valid_until = ?, contested = 0 "
                               "WHERE memory_id = ? AND valid_until IS NULL", (now, memory_id))
        elif state == "conflict":
            self._conn.execute("UPDATE edges SET contested = 1 WHERE memory_id = ? "
                               "AND valid_until IS NULL", (memory_id,))
        elif state in ("active", "held"):
            self._conn.execute("UPDATE edges SET contested = 0, valid_until = NULL WHERE memory_id = ?",
                               (memory_id,))

    def set_state(self, memory_id: str, state: str, reason: str = "") -> Memory:
        if state not in STATES:
            raise ValueError(f"Unknown state {state!r}")
        fields: dict[str, Any] = {"state": state}
        if reason:
            fields["reason"] = reason
        return self._set(memory_id, **fields)

    def supersede(self, memory_id: str, by: str | None, reason: str = "") -> Memory:
        return self._set(memory_id, state="superseded", superseded_at=time.time(),
                         superseded_by=by, reason=reason)

    def approve(self, memory_id: str) -> Memory:
        m = self.get(memory_id)
        if m is None:
            raise LookupError(memory_id)
        # Approving a held memory puts it in use; approval also means you
        # vouch for it, so it starts at full confidence.
        state = "active" if m.state == "held" else m.state
        return self._set(memory_id, approved=1, state=state, confidence=max(m.confidence, 1.0))

    def set_pinned(self, memory_id: str, pinned: bool) -> Memory:
        return self._set(memory_id, pinned=int(pinned))

    def set_embedding(self, memory_id: str, vec: list[float], model: str) -> None:
        with write_lock:
            self._conn.execute("UPDATE memories SET embedding = ?, embed_model = ? WHERE id = ?",
                               (to_blob(vec), model, memory_id))
            self._conn.commit()
            self._vectors = None

    def reinforce(self, memory_id: str, src: SourceIn, *, delta: float = 0.08) -> Memory:
        """A repeat: one more source and a little more confidence, at most
        once per session. The text is left as it is."""
        m = self.get(memory_id)
        if m is None:
            raise LookupError(memory_id)
        if self.has_source_session(memory_id, src.session_id):
            return m
        now = time.time()
        with write_lock:
            self._add_source(memory_id, src, "support", now)
            self._conn.execute(
                "UPDATE memories SET evidence = evidence + 1, confidence = MIN(1.0, confidence + ?), "
                "updated_at = ? WHERE id = ?",
                (delta, now, memory_id),
            )
            self._conn.commit()
        m2 = self.get(memory_id)
        assert m2 is not None
        return m2

    def add_source(self, memory_id: str, src: SourceIn, kind: str = "support") -> None:
        """A source without the evidence a repeat adds. kind "echo": a
        session repeating a memory it was shown, kept for the audit trail."""
        with write_lock:
            self._add_source(memory_id, src, kind, time.time())
            self._conn.commit()

    def adjust_confidence(self, memory_id: str, delta: float) -> None:
        with write_lock:
            self._conn.execute(
                "UPDATE memories SET confidence = MAX(0.0, MIN(1.0, confidence + ?)) WHERE id = ?",
                (delta, memory_id),
            )
            self._conn.commit()

    def record_use(self, memory_ids: list[str], session_id: str, how: str) -> None:
        """how: "hinted", "opened" or "searched" (listed by the session's
        own search_memory: recorded so a repeat counts as an echo, but not
        counted as a hint)."""
        if not memory_ids:
            return
        col = how if how in ("hinted", "searched") else "opened"
        now = time.time()
        with write_lock:
            for mid in memory_ids:
                self._conn.execute(
                    "INSERT INTO memory_uses (memory_id, session_id, ts, how) VALUES (?,?,?,?)",
                    (mid, session_id, now, col),
                )
                if col == "searched":
                    continue
                self._conn.execute(
                    f"UPDATE memories SET {col} = {col} + 1, last_used = ? WHERE id = ?",
                    (now, mid),
                )
            self._conn.commit()

    def delete(self, memory_id: str) -> None:
        with write_lock:
            cur = self._conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
            if cur.rowcount == 0:
                raise LookupError(memory_id)
            for table in ("memory_versions", "memory_sources", "memory_uses", "memory_fts"):
                self._conn.execute(f"DELETE FROM {table} WHERE memory_id = ?", (memory_id,))
            self._conn.execute("DELETE FROM memory_conflicts WHERE old_id = ? OR new_id = ?",
                               (memory_id, memory_id))
            self._conn.execute("DELETE FROM edges WHERE memory_id = ?", (memory_id,))
            self._conn.execute("DELETE FROM memory_entities WHERE memory_id = ?", (memory_id,))
            self._conn.commit()
            self._vectors = None

    # ── for undo ─────────────────────────────────────────────────────────

    def latest_version_id(self, memory_id: str) -> int | None:
        r = self._conn.execute("SELECT MAX(id) FROM memory_versions WHERE memory_id = ?",
                               (memory_id,)).fetchone()
        return int(r[0]) if r and r[0] is not None else None

    def remove_support(self, memory_id: str, session_id: str) -> None:
        """Take back a repeat: drop that session's supporting source and
        the evidence it added."""
        with write_lock:
            self._conn.execute(
                "DELETE FROM memory_sources WHERE memory_id = ? AND session_id = ? "
                "AND kind = 'echo'",
                (memory_id, session_id),
            )
            cur = self._conn.execute(
                "DELETE FROM memory_sources WHERE memory_id = ? AND session_id = ? AND kind = 'support'",
                (memory_id, session_id),
            )
            if cur.rowcount:
                self._conn.execute(
                    "UPDATE memories SET evidence = MAX(1, evidence - 1) WHERE id = ?", (memory_id,))
            self._conn.commit()

    def restore_fields(self, memory_id: str, **fields: Any) -> Memory:
        """Put back fields an undo recorded (state, scope, confidence,
        superseded_by, reason...)."""
        allowed = {"state", "scope", "confidence", "superseded_by", "superseded_at", "reason",
                   "approved"}
        return self._set(memory_id, **{k: v for k, v in fields.items() if k in allowed})

    # ── conflicts ────────────────────────────────────────────────────────

    @staticmethod
    def _conflict(r: Any) -> Conflict:
        return Conflict(id=r["id"], old_id=r["old_id"], new_id=r["new_id"], opened_at=r["opened_at"],
                        needed=r["needed"], seen=json.loads(r["seen"] or "[]"), state=r["state"],
                        outcome=r["outcome"], settled_at=r["settled_at"])

    def open_conflict(self, old_id: str, new_id: str, needed: int) -> Conflict:
        with write_lock:
            cur = self._conn.execute(
                "INSERT INTO memory_conflicts (old_id, new_id, opened_at, needed) VALUES (?,?,?,?)",
                (old_id, new_id, time.time(), needed),
            )
            self._conn.commit()
        c = self.conflict(int(cur.lastrowid or 0))
        assert c is not None
        return c

    def conflict(self, conflict_id: int) -> Conflict | None:
        r = self._conn.execute("SELECT * FROM memory_conflicts WHERE id = ?", (conflict_id,)).fetchone()
        return self._conflict(r) if r else None

    def conflicts(self, state: str = "open") -> list[Conflict]:
        rows = self._conn.execute(
            "SELECT * FROM memory_conflicts WHERE state = ? ORDER BY id DESC", (state,)).fetchall()
        return [self._conflict(r) for r in rows]

    def conflicts_for(self, memory_id: str) -> list[Conflict]:
        rows = self._conn.execute(
            "SELECT * FROM memory_conflicts WHERE state = 'open' AND (old_id = ? OR new_id = ?)",
            (memory_id, memory_id)).fetchall()
        return [self._conflict(r) for r in rows]

    def update_conflict(self, conflict_id: int, **fields: Any) -> None:
        if "seen" in fields:
            fields["seen"] = json.dumps(fields["seen"])
        cols = ", ".join(f"{k} = ?" for k in fields)
        with write_lock:
            self._conn.execute(f"UPDATE memory_conflicts SET {cols} WHERE id = ?",
                               [*fields.values(), conflict_id])
            self._conn.commit()

    def delete_conflict(self, conflict_id: int) -> None:
        with write_lock:
            self._conn.execute("DELETE FROM memory_conflicts WHERE id = ?", (conflict_id,))
            self._conn.commit()

    # ── activity ─────────────────────────────────────────────────────────

    def log_activity(self, kind: str, title: str, detail: str = "", items: list[dict] | None = None,
                     undo: list[dict] | None = None) -> int:
        with write_lock:
            cur = self._conn.execute(
                "INSERT INTO memory_activity (ts, kind, title, detail, items, undo) VALUES (?,?,?,?,?,?)",
                (time.time(), kind, title, detail, json.dumps(items or []), json.dumps(undo or [])),
            )
            self._conn.commit()
        return int(cur.lastrowid or 0)

    def activity(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM memory_activity ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [{"id": r["id"], "ts": r["ts"], "kind": r["kind"], "title": r["title"],
                 "detail": r["detail"], "items": json.loads(r["items"] or "[]"),
                 "can_undo": bool(json.loads(r["undo"] or "[]")) and r["undone_at"] is None,
                 "undone_at": r["undone_at"]} for r in rows]

    def activity_undo(self, activity_id: int) -> list[dict] | None:
        """The undo steps of one activity row, or None if it's gone or
        already undone."""
        r = self._conn.execute("SELECT undo, undone_at FROM memory_activity WHERE id = ?",
                               (activity_id,)).fetchone()
        if r is None or r["undone_at"] is not None:
            return None
        return json.loads(r["undo"] or "[]")

    def mark_undone(self, activity_id: int) -> None:
        with write_lock:
            self._conn.execute("UPDATE memory_activity SET undone_at = ? WHERE id = ?",
                               (time.time(), activity_id))
            self._conn.commit()
