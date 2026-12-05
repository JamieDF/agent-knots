"""The knowledge store: knowledge bases, their sources, documents, chunks,
attachments, uses and activity, in state.db.

Ids are readable: a knowledge base is a slug of its name ("stripe-docs"),
a document is "<kb>/d<n>" and a chunk "<kb>#<n>", which is what hints and
tools show agents (as kb:stripe-docs#41).
"""

from __future__ import annotations

import json
import re
import threading
import time
from array import array
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from agent_knots.memory.models import from_blob, to_blob
from agent_knots.memory.store import fts_query
from agent_knots.storage.db import get_connection

SOURCE_KINDS = ("folder", "repo_path", "url", "upload", "agent")
DOC_STATES = ("active", "held", "rejected")
ADDITIONS = ("off", "hold", "use")
TARGETS = ("everywhere", "workspace", "role", "workspace_role", "lead")
MODES = ("hints", "search")

# Names the API uses under /api/knowledge/, which a knowledge base id can't be.
RESERVED = {"settings", "targets", "unapproved"}

write_lock = threading.RLock()


@dataclass
class KnowledgeBase:
    id: str
    seq: int
    name: str
    description: str = ""
    enabled: bool = True
    agent_additions: str = "hold"
    created_at: float = 0.0
    updated_at: float = 0.0
    indexed_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Source:
    id: str
    kb_id: str
    kind: str
    location: str = ""
    options: dict[str, Any] = field(default_factory=dict)
    state: dict[str, Any] = field(default_factory=dict)
    created_at: float = 0.0
    checked_at: float | None = None
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Document:
    id: str
    kb_id: str
    source_id: str
    path: str
    title: str = ""
    summary: str = ""
    content_hash: str = ""
    version: str = ""
    modified_at: float | None = None
    indexed_at: float = 0.0
    state: str = "active"
    author: str = ""
    session_id: str = ""
    task_id: str = ""
    project_id: str = ""
    about: str = ""
    reason: str = ""
    chunks: int = 0
    hinted: int = 0
    opened: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Chunk:
    id: str
    kb_id: str
    document_id: str
    position: int
    heading: str
    text: str
    tokens: int = 0
    has_embedding: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ChunkIn:
    heading: str
    text: str
    tokens: int
    vector: list[float] | None = None
    model: str = ""


@dataclass
class Attachment:
    kb_id: str
    target: str
    workspace: str = ""
    role: str = ""
    mode: str = "hints"
    id: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def applies(self, workspace: str, role: str) -> bool:
        """Whether this attachment covers a session in workspace with role
        ("lead" for a lead)."""
        if self.target == "everywhere":
            return True
        if self.target == "workspace":
            return bool(workspace) and self.workspace == workspace
        if self.target == "role":
            return bool(role) and self.role == role
        if self.target == "workspace_role":
            return bool(workspace) and self.workspace == workspace and self.role == role
        if self.target == "lead":
            return role == "lead" and (not self.workspace or self.workspace == workspace)
        return False


def slug(name: str) -> str:
    out = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return out[:40].strip("-") or "kb"


def parse_chunk_ref(ref: str) -> str:
    """'kb:stripe#41', '[kb:stripe#41]' or 'stripe#41' -> 'stripe#41'."""
    ref = ref.strip().strip("[]").strip()
    if ref.startswith("kb:"):
        ref = ref[3:]
    return ref


def _serialised(cls: type) -> type:
    """Run every public method under write_lock. The SQLite connection is
    shared by every thread, and agents call tools in parallel: two
    unguarded searches at once can read each other's rows."""
    import functools

    for name, fn in list(vars(cls).items()):
        if name.startswith("_") or not callable(fn):
            continue

        def wrap(f: Any) -> Any:
            @functools.wraps(f)
            def locked(*args: Any, **kwargs: Any) -> Any:
                with write_lock:
                    return f(*args, **kwargs)

            return locked

        setattr(cls, name, wrap(fn))
    return cls


@_serialised
class KnowledgeStore:
    def __init__(self, db_path: Path) -> None:
        self._db_path = Path(db_path)
        # kb id -> {chunk id: (vector, document id)} for in-use documents;
        # dropped for a knowledge base on any write to its chunks.
        self._vectors: dict[str, dict[str, tuple[array, str]]] = {}

    @property
    def _conn(self):
        return get_connection(self._db_path)

    def _drop_vectors(self, kb_id: str | None = None) -> None:
        if kb_id is None:
            self._vectors.clear()
        else:
            self._vectors.pop(kb_id, None)

    # ── knowledge bases ──────────────────────────────────────────────────

    @staticmethod
    def _kb(r: Any) -> KnowledgeBase:
        return KnowledgeBase(
            id=r["id"],
            seq=r["seq"],
            name=r["name"],
            description=r["description"],
            enabled=bool(r["enabled"]),
            agent_additions=r["agent_additions"],
            created_at=r["created_at"],
            updated_at=r["updated_at"],
            indexed_at=r["indexed_at"],
        )

    def create_kb(
        self, name: str, description: str = "", agent_additions: str = "hold"
    ) -> KnowledgeBase:
        name = " ".join(name.split())[:80]
        if not name:
            raise ValueError("A knowledge base needs a name")
        if agent_additions not in ADDITIONS:
            agent_additions = "hold"
        now = time.time()
        with write_lock:
            c = self._conn
            base = slug(name)
            if base in RESERVED:
                base += "-kb"
            kid, n = base, 2
            while c.execute("SELECT 1 FROM knowledge_bases WHERE id = ?", (kid,)).fetchone():
                kid, n = f"{base}-{n}", n + 1
            seq = int(
                c.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM knowledge_bases").fetchone()[0]
            )
            c.execute(
                "INSERT INTO knowledge_bases (id, seq, name, description, agent_additions, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (kid, seq, name, description.strip()[:500], agent_additions, now, now),
            )
            c.commit()
        kb = self.get_kb(kid)
        assert kb is not None
        return kb

    def get_kb(self, kb_id: str) -> KnowledgeBase | None:
        r = self._conn.execute("SELECT * FROM knowledge_bases WHERE id = ?", (kb_id,)).fetchone()
        return self._kb(r) if r else None

    def list_kbs(self) -> list[KnowledgeBase]:
        rows = self._conn.execute("SELECT * FROM knowledge_bases ORDER BY seq").fetchall()
        return [self._kb(r) for r in rows]

    def update_kb(self, kb_id: str, **changes: Any) -> KnowledgeBase:
        allowed = {"name", "description", "enabled", "agent_additions", "indexed_at"}
        sets, args = [], []
        for k, v in changes.items():
            if k not in allowed or v is None:
                continue
            if k == "agent_additions" and v not in ADDITIONS:
                raise ValueError(f"agent_additions must be one of {', '.join(ADDITIONS)}")
            if k == "name":
                v = " ".join(str(v).split())[:80]
                if not v:
                    raise ValueError("A knowledge base needs a name")
            if k == "enabled":
                v = int(bool(v))
            sets.append(f"{k} = ?")
            args.append(v)
        with write_lock:
            if sets:
                sets.append("updated_at = ?")
                args.append(time.time())
                self._conn.execute(
                    f"UPDATE knowledge_bases SET {', '.join(sets)} WHERE id = ?", [*args, kb_id]
                )
                self._conn.commit()
        self._drop_vectors(kb_id)
        kb = self.get_kb(kb_id)
        if kb is None:
            raise KeyError(kb_id)
        return kb

    def delete_kb(self, kb_id: str) -> None:
        with write_lock:
            c = self._conn
            ids = [r[0] for r in c.execute("SELECT id FROM kb_chunks WHERE kb_id = ?", (kb_id,))]
            self._delete_fts(ids)
            for table in (
                "kb_chunks",
                "kb_documents",
                "kb_sources",
                "kb_attachments",
                "kb_uses",
                "kb_activity",
            ):
                c.execute(f"DELETE FROM {table} WHERE kb_id = ?", (kb_id,))
            c.execute("DELETE FROM knowledge_bases WHERE id = ?", (kb_id,))
            c.commit()
        self._drop_vectors(kb_id)

    def _next(self, kb_id: str, column: str, n: int = 1) -> int:
        """Reserve n ids from a knowledge base's counter; returns the first."""
        c = self._conn
        first = c.execute(f"SELECT {column} FROM knowledge_bases WHERE id = ?", (kb_id,)).fetchone()
        if first is None:
            raise KeyError(kb_id)
        c.execute(f"UPDATE knowledge_bases SET {column} = {column} + ? WHERE id = ?", (n, kb_id))
        return int(first[0])

    # ── sources ──────────────────────────────────────────────────────────

    @staticmethod
    def _source(r: Any) -> Source:
        return Source(
            id=r["id"],
            kb_id=r["kb_id"],
            kind=r["kind"],
            location=r["location"],
            options=json.loads(r["options"] or "{}"),
            state=json.loads(r["state"] or "{}"),
            created_at=r["created_at"],
            checked_at=r["checked_at"],
            error=r["error"],
        )

    def add_source(
        self, kb_id: str, kind: str, location: str = "", options: dict[str, Any] | None = None
    ) -> Source:
        if kind not in SOURCE_KINDS:
            raise ValueError(f"Unknown source kind {kind!r}")
        with write_lock:
            c = self._conn
            if c.execute("SELECT 1 FROM knowledge_bases WHERE id = ?", (kb_id,)).fetchone() is None:
                raise KeyError(kb_id)
            n = int(
                c.execute("SELECT COUNT(*) FROM kb_sources WHERE kb_id = ?", (kb_id,)).fetchone()[0]
            )
            sid = f"{kb_id}/s{n + 1}"
            while c.execute("SELECT 1 FROM kb_sources WHERE id = ?", (sid,)).fetchone():
                n += 1
                sid = f"{kb_id}/s{n + 1}"
            c.execute(
                "INSERT INTO kb_sources (id, kb_id, kind, location, options, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (sid, kb_id, kind, location, json.dumps(options or {}), time.time()),
            )
            c.commit()
        src = self.get_source(sid)
        assert src is not None
        return src

    def get_source(self, source_id: str) -> Source | None:
        r = self._conn.execute("SELECT * FROM kb_sources WHERE id = ?", (source_id,)).fetchone()
        return self._source(r) if r else None

    def sources(self, kb_id: str | None = None) -> list[Source]:
        if kb_id is None:
            rows = self._conn.execute("SELECT * FROM kb_sources ORDER BY created_at").fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM kb_sources WHERE kb_id = ? ORDER BY created_at", (kb_id,)
            ).fetchall()
        return [self._source(r) for r in rows]

    def agent_source(self, kb_id: str) -> Source:
        """The built-in Agent notes source, made on first use."""
        for s in self.sources(kb_id):
            if s.kind == "agent":
                return s
        return self.add_source(kb_id, "agent", "Agent notes")

    def set_source_state(
        self, source_id: str, state: dict[str, Any] | None = None, error: str = ""
    ) -> None:
        with write_lock:
            if state is None:
                self._conn.execute(
                    "UPDATE kb_sources SET checked_at = ?, error = ? WHERE id = ?",
                    (time.time(), error[:500], source_id),
                )
            else:
                self._conn.execute(
                    "UPDATE kb_sources SET state = ?, checked_at = ?, error = ? WHERE id = ?",
                    (json.dumps(state), time.time(), error[:500], source_id),
                )
            self._conn.commit()

    def delete_source(self, source_id: str) -> None:
        src = self.get_source(source_id)
        if src is None:
            return
        for d in self.documents_for_source(source_id):
            self.delete_document(d.id)
        with write_lock:
            self._conn.execute("DELETE FROM kb_sources WHERE id = ?", (source_id,))
            self._conn.commit()

    # ── documents ────────────────────────────────────────────────────────

    @staticmethod
    def _doc(r: Any) -> Document:
        return Document(
            id=r["id"],
            kb_id=r["kb_id"],
            source_id=r["source_id"],
            path=r["path"],
            title=r["title"],
            summary=r["summary"],
            content_hash=r["content_hash"],
            version=r["version"],
            modified_at=r["modified_at"],
            indexed_at=r["indexed_at"],
            state=r["state"],
            author=r["author"],
            session_id=r["session_id"],
            task_id=r["task_id"],
            project_id=r["project_id"],
            about=r["about"],
            reason=r["reason"],
            chunks=r["chunks"],
            hinted=r["hinted"],
            opened=r["opened"],
        )

    def get_document(self, doc_id: str) -> Document | None:
        r = self._conn.execute("SELECT * FROM kb_documents WHERE id = ?", (doc_id,)).fetchone()
        return self._doc(r) if r else None

    def get_documents(self, ids: list[str]) -> dict[str, Document]:
        if not ids:
            return {}
        marks = ",".join("?" * len(ids))
        rows = self._conn.execute(
            f"SELECT * FROM kb_documents WHERE id IN ({marks})", ids
        ).fetchall()
        return {r["id"]: self._doc(r) for r in rows}

    def document_body(self, doc_id: str) -> str | None:
        """The stored text of an agent note (sources keep theirs at the source)."""
        r = self._conn.execute("SELECT body FROM kb_documents WHERE id = ?", (doc_id,)).fetchone()
        return r[0] if r else None

    def documents(
        self,
        kb_id: str | None = None,
        *,
        state: str | None = None,
        source_id: str = "",
        query: str = "",
        limit: int = 200,
        offset: int = 0,
    ) -> tuple[list[Document], int]:
        where, args = [], []
        if kb_id is not None:
            where.append("kb_id = ?")
            args.append(kb_id)
        if state:
            where.append("state = ?")
            args.append(state)
        if source_id:
            where.append("source_id = ?")
            args.append(source_id)
        if query:
            where.append("(path LIKE ? OR title LIKE ?)")
            args += [f"%{query}%", f"%{query}%"]
        clause = ("WHERE " + " AND ".join(where)) if where else ""
        total = int(
            self._conn.execute(f"SELECT COUNT(*) FROM kb_documents {clause}", args).fetchone()[0]
        )
        rows = self._conn.execute(
            f"SELECT * FROM kb_documents {clause} ORDER BY path LIMIT ? OFFSET ?",
            [*args, limit, offset],
        ).fetchall()
        return [self._doc(r) for r in rows], total

    def documents_for_source(self, source_id: str) -> list[Document]:
        rows = self._conn.execute(
            "SELECT * FROM kb_documents WHERE source_id = ?", (source_id,)
        ).fetchall()
        return [self._doc(r) for r in rows]

    def save_document(
        self,
        kb_id: str,
        source_id: str,
        path: str,
        *,
        title: str,
        content_hash: str,
        chunks: list[ChunkIn],
        version: str = "",
        modified_at: float | None = None,
        doc_id: str = "",
        state: str = "active",
        author: str = "",
        session_id: str = "",
        task_id: str = "",
        project_id: str = "",
        about: str = "",
        body: str | None = None,
    ) -> Document:
        """Create a document, or replace an existing one's text and chunks
        (keeping its id, summary aside, and use counts)."""
        now = time.time()
        with write_lock:
            c = self._conn
            old = None
            if doc_id:
                old = c.execute("SELECT * FROM kb_documents WHERE id = ?", (doc_id,)).fetchone()
            if old is None:
                doc_id = f"{kb_id}/d{self._next(kb_id, 'next_doc')}"
                c.execute(
                    "INSERT INTO kb_documents (id, kb_id, source_id, path, title, content_hash, "
                    "version, modified_at, indexed_at, state, author, session_id, task_id, "
                    "project_id, about, body) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        doc_id,
                        kb_id,
                        source_id,
                        path,
                        title[:300],
                        content_hash,
                        version,
                        modified_at,
                        now,
                        state,
                        author,
                        session_id,
                        task_id,
                        project_id,
                        about,
                        body,
                    ),
                )
            else:
                # The text changed, so the old summary no longer fits.
                c.execute(
                    "UPDATE kb_documents SET path = ?, title = ?, content_hash = ?, version = ?, "
                    "modified_at = ?, indexed_at = ?, summary = '', body = COALESCE(?, body) "
                    "WHERE id = ?",
                    (path, title[:300], content_hash, version, modified_at, now, body, doc_id),
                )
            self._replace_chunks(kb_id, doc_id, chunks)
            c.commit()
        self._drop_vectors(kb_id)
        d = self.get_document(doc_id)
        assert d is not None
        return d

    def _replace_chunks(self, kb_id: str, doc_id: str, chunks: list[ChunkIn]) -> None:
        c = self._conn
        old = [r[0] for r in c.execute("SELECT id FROM kb_chunks WHERE document_id = ?", (doc_id,))]
        self._delete_fts(old)
        c.execute("DELETE FROM kb_chunks WHERE document_id = ?", (doc_id,))
        first = self._next(kb_id, "next_chunk", len(chunks)) if chunks else 0
        for i, ch in enumerate(chunks):
            cid = f"{kb_id}#{first + i}"
            c.execute(
                "INSERT INTO kb_chunks (id, kb_id, document_id, position, heading, text, tokens, "
                "embedding, embed_model) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    cid,
                    kb_id,
                    doc_id,
                    i,
                    ch.heading,
                    ch.text,
                    ch.tokens,
                    to_blob(ch.vector) if ch.vector is not None else None,
                    ch.model if ch.vector else "",
                ),
            )
            c.execute(
                "INSERT INTO kb_fts (chunk_id, heading, text) VALUES (?, ?, ?)",
                (cid, ch.heading, ch.text),
            )
        c.execute("UPDATE kb_documents SET chunks = ? WHERE id = ?", (len(chunks), doc_id))

    def _delete_fts(self, chunk_ids: list[str]) -> None:
        for i in range(0, len(chunk_ids), 500):
            part = chunk_ids[i : i + 500]
            marks = ",".join("?" * len(part))
            self._conn.execute(f"DELETE FROM kb_fts WHERE chunk_id IN ({marks})", part)

    def touch_document(self, doc_id: str, version: str, modified_at: float | None) -> None:
        """Unchanged content under a new version marker: remember the marker."""
        with write_lock:
            self._conn.execute(
                "UPDATE kb_documents SET version = ?, modified_at = ? WHERE id = ?",
                (version, modified_at, doc_id),
            )
            self._conn.commit()

    def delete_document(self, doc_id: str) -> None:
        d = self.get_document(doc_id)
        if d is None:
            return
        with write_lock:
            c = self._conn
            ids = [
                r[0] for r in c.execute("SELECT id FROM kb_chunks WHERE document_id = ?", (doc_id,))
            ]
            self._delete_fts(ids)
            c.execute("DELETE FROM kb_chunks WHERE document_id = ?", (doc_id,))
            c.execute("DELETE FROM kb_documents WHERE id = ?", (doc_id,))
            c.commit()
        self._drop_vectors(d.kb_id)

    def set_summary(self, doc_id: str, summary: str) -> None:
        with write_lock:
            self._conn.execute(
                "UPDATE kb_documents SET summary = ? WHERE id = ?",
                (" ".join(summary.split())[:240], doc_id),
            )
            self._conn.commit()

    def set_document_state(self, doc_id: str, state: str, reason: str = "") -> Document:
        if state not in DOC_STATES:
            raise ValueError(f"Unknown state {state!r}")
        d = self.get_document(doc_id)
        if d is None:
            raise KeyError(doc_id)
        with write_lock:
            self._conn.execute(
                "UPDATE kb_documents SET state = ?, reason = ? WHERE id = ?",
                (state, reason[:500], doc_id),
            )
            self._conn.commit()
        self._drop_vectors(d.kb_id)
        out = self.get_document(doc_id)
        assert out is not None
        return out

    def missing_summaries(self, limit: int = 20) -> list[Document]:
        rows = self._conn.execute(
            "SELECT d.* FROM kb_documents d JOIN knowledge_bases k ON k.id = d.kb_id "
            "WHERE d.summary = '' AND d.state != 'rejected' AND d.chunks > 0 AND k.enabled = 1 "
            "ORDER BY d.indexed_at LIMIT ?",
            (limit,),
        ).fetchall()
        return [self._doc(r) for r in rows]

    def corrections_for(self, doc_id: str) -> list[Document]:
        rows = self._conn.execute(
            "SELECT * FROM kb_documents WHERE about = ? AND state != 'rejected' "
            "ORDER BY indexed_at",
            (doc_id,),
        ).fetchall()
        return [self._doc(r) for r in rows]

    # ── chunks ───────────────────────────────────────────────────────────

    @staticmethod
    def _chunk(r: Any) -> Chunk:
        return Chunk(
            id=r["id"],
            kb_id=r["kb_id"],
            document_id=r["document_id"],
            position=r["position"],
            heading=r["heading"],
            text=r["text"],
            tokens=r["tokens"],
            has_embedding=r["embedding"] is not None,
        )

    def get_chunk(self, chunk_id: str) -> Chunk | None:
        r = self._conn.execute(
            "SELECT * FROM kb_chunks WHERE id = ?", (parse_chunk_ref(chunk_id),)
        ).fetchone()
        return self._chunk(r) if r else None

    def get_chunks(self, ids: list[str]) -> dict[str, Chunk]:
        if not ids:
            return {}
        marks = ",".join("?" * len(ids))
        rows = self._conn.execute(f"SELECT * FROM kb_chunks WHERE id IN ({marks})", ids).fetchall()
        return {r["id"]: self._chunk(r) for r in rows}

    def chunks_of(self, doc_id: str, start: int = 0, end: int | None = None) -> list[Chunk]:
        """A document's chunks from position start to end (inclusive)."""
        end = 10**9 if end is None else end
        rows = self._conn.execute(
            "SELECT * FROM kb_chunks WHERE document_id = ? AND position BETWEEN ? AND ? "
            "ORDER BY position",
            (doc_id, start, end),
        ).fetchall()
        return [self._chunk(r) for r in rows]

    def keyword_search(self, query: str, kb_ids: list[str], limit: int = 30) -> list[str]:
        q = fts_query(query)
        if not q or not kb_ids:
            return []
        marks = ",".join("?" * len(kb_ids))
        try:
            rows = self._conn.execute(
                "SELECT f.chunk_id FROM kb_fts f JOIN kb_chunks c ON c.id = f.chunk_id "
                "JOIN kb_documents d ON d.id = c.document_id "
                f"WHERE kb_fts MATCH ? AND c.kb_id IN ({marks}) AND d.state = 'active' "
                "ORDER BY bm25(kb_fts, 0, 2.0, 1.0) LIMIT ?",
                [q, *kb_ids, limit],
            ).fetchall()
        except Exception:
            return []
        return [r[0] for r in rows]

    def vectors(self, kb_id: str) -> dict[str, tuple[array, str]]:
        """chunk id -> (normalised vector, document id), in-use documents only."""
        cached = self._vectors.get(kb_id)
        if cached is not None:
            return cached
        rows = self._conn.execute(
            "SELECT c.id, c.embedding, c.document_id FROM kb_chunks c "
            "JOIN kb_documents d ON d.id = c.document_id "
            "WHERE c.kb_id = ? AND d.state = 'active' AND c.embedding IS NOT NULL",
            (kb_id,),
        ).fetchall()
        out: dict[str, tuple[array, str]] = {}
        for r in rows:
            vec = from_blob(r[1])
            if vec is not None:
                out[r[0]] = (vec, r[2])
        self._vectors[kb_id] = out
        return out

    def missing_embeddings(self, model: str, limit: int = 32, kb_id: str = "") -> list[Chunk]:
        sql = "SELECT * FROM kb_chunks WHERE (embedding IS NULL OR embed_model != ?)"
        args: list[Any] = [model]
        if kb_id:
            sql += " AND kb_id = ?"
            args.append(kb_id)
        rows = self._conn.execute(sql + " LIMIT ?", (*args, limit)).fetchall()
        return [self._chunk(r) for r in rows]

    def set_embeddings(self, items: list[tuple[str, list[float]]], model: str) -> None:
        kbs = set()
        with write_lock:
            for cid, vec in items:
                self._conn.execute(
                    "UPDATE kb_chunks SET embedding = ?, embed_model = ? WHERE id = ?",
                    (to_blob(vec), model, cid),
                )
                kbs.add(cid.split("#", 1)[0])
            self._conn.commit()
        for k in kbs:
            self._drop_vectors(k)

    # ── attachments ──────────────────────────────────────────────────────

    @staticmethod
    def _att(r: Any) -> Attachment:
        return Attachment(
            id=r["id"],
            kb_id=r["kb_id"],
            target=r["target"],
            workspace=r["workspace"],
            role=r["role"],
            mode=r["mode"],
        )

    def attachments(self, kb_id: str | None = None) -> list[Attachment]:
        if kb_id is None:
            rows = self._conn.execute("SELECT * FROM kb_attachments ORDER BY id").fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM kb_attachments WHERE kb_id = ? ORDER BY id", (kb_id,)
            ).fetchall()
        return [self._att(r) for r in rows]

    def set_attachments(self, kb_id: str, items: list[Attachment]) -> list[Attachment]:
        clean: list[Attachment] = []
        seen = set()
        for a in items:
            if a.target not in TARGETS:
                raise ValueError(f"Unknown target {a.target!r}")
            if a.mode not in MODES:
                raise ValueError(f"Unknown mode {a.mode!r}")
            ws = a.workspace if a.target in ("workspace", "workspace_role", "lead") else ""
            role = a.role if a.target in ("role", "workspace_role") else ""
            if a.target in ("workspace", "workspace_role") and not ws:
                raise ValueError("Pick a workspace")
            if a.target in ("role", "workspace_role") and not role:
                raise ValueError("Pick a role")
            key = (a.target, ws, role)
            if key in seen:
                continue
            seen.add(key)
            clean.append(
                Attachment(kb_id=kb_id, target=a.target, workspace=ws, role=role, mode=a.mode)
            )
        with write_lock:
            self._conn.execute("DELETE FROM kb_attachments WHERE kb_id = ?", (kb_id,))
            for a in clean:
                self._conn.execute(
                    "INSERT INTO kb_attachments (kb_id, target, workspace, role, mode) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (kb_id, a.target, a.workspace, a.role, a.mode),
                )
            self._conn.commit()
        return self.attachments(kb_id)

    # ── uses and activity ────────────────────────────────────────────────

    def record_use(self, chunk_ids: list[str], session_id: str, how: str) -> None:
        chunks = self.get_chunks(chunk_ids)
        if not chunks:
            return
        now = time.time()
        col = {"hinted": "hinted", "opened": "opened"}.get(how)
        with write_lock:
            for ch in chunks.values():
                self._conn.execute(
                    "INSERT INTO kb_uses (chunk_id, document_id, kb_id, session_id, ts, how) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (ch.id, ch.document_id, ch.kb_id, session_id, now, how),
                )
            if col:
                for doc_id in {ch.document_id for ch in chunks.values()}:
                    self._conn.execute(
                        f"UPDATE kb_documents SET {col} = {col} + 1 WHERE id = ?", (doc_id,)
                    )
            self._conn.commit()

    def uses(self, kb_id: str, since: float) -> dict[str, int]:
        rows = self._conn.execute(
            "SELECT how, COUNT(*) FROM kb_uses WHERE kb_id = ? AND ts >= ? GROUP BY how",
            (kb_id, since),
        ).fetchall()
        return {r[0]: int(r[1]) for r in rows}

    def session_additions(self, session_id: str) -> int:
        return int(
            self._conn.execute(
                "SELECT COUNT(*) FROM kb_documents WHERE session_id = ? AND author LIKE 'agent:%'",
                (session_id,),
            ).fetchone()[0]
        )

    def log(self, kb_id: str, kind: str, title: str, detail: str = "") -> None:
        with write_lock:
            self._conn.execute(
                "INSERT INTO kb_activity (kb_id, ts, kind, title, detail) VALUES (?, ?, ?, ?, ?)",
                (kb_id, time.time(), kind, title[:300], detail[:4000]),
            )
            self._conn.commit()

    def activity(self, kb_id: str, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM kb_activity WHERE kb_id = ? ORDER BY id DESC LIMIT ?", (kb_id, limit)
        ).fetchall()
        return [dict(r) for r in rows]

    def counts(self, kb_id: str) -> dict[str, int]:
        c = self._conn

        def one(sql: str, *args: Any) -> int:
            return int(c.execute(sql, args).fetchone()[0])

        return {
            "documents": one(
                "SELECT COUNT(*) FROM kb_documents WHERE kb_id = ? AND state = 'active'", kb_id
            ),
            "held": one(
                "SELECT COUNT(*) FROM kb_documents WHERE kb_id = ? AND state = 'held'", kb_id
            ),
            "chunks": one(
                "SELECT COUNT(*) FROM kb_chunks c JOIN kb_documents d ON d.id = c.document_id "
                "WHERE c.kb_id = ? AND d.state = 'active'",
                kb_id,
            ),
            "unembedded": one(
                "SELECT COUNT(*) FROM kb_chunks WHERE kb_id = ? AND embedding IS NULL", kb_id
            ),
            "unsummarised": one(
                "SELECT COUNT(*) FROM kb_documents WHERE kb_id = ? AND summary = '' "
                "AND state != 'rejected' AND chunks > 0",
                kb_id,
            ),
        }

    def held_total(self) -> int:
        return int(
            self._conn.execute("SELECT COUNT(*) FROM kb_documents WHERE state = 'held'").fetchone()[
                0
            ]
        )
