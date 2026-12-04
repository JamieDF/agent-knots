"""The knowledge graph: the things memories are about, and dated relations
between them.

Entities come two ways, neither costing a model call:

- free: a memory's workspace and task (from its source), and file paths
  its text names;
- from the curator: its existing reply lists each memory's entities and
  relations ("agent-knots uses uv").

A name is matched to an existing entity by alias first (case and
punctuation aside), then by embedding similarity of 0.9 or more, and
only then made new; the name it went by becomes an alias.

An edge carries the memory it came from. When that memory is replaced
(no longer true), the edge gets an end date; while it's in an unsettled
conflict the edge is contested (memory/store.py keeps that in step).

Search uses the graph as a third ranked list beside keywords and meaning:
memories linked to an entity the query names, then memories one relation
away.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import asdict, dataclass
from typing import Any

from agent_knots.memory import models
from agent_knots.memory.search import embedding_for
from agent_knots.memory.settings import MemorySettings
from agent_knots.memory.settings import load as load_settings
from agent_knots.memory.store import Memory, MemoryStore, SourceIn, _write_lock

logger = logging.getLogger(__name__)

SAME_ENTITY = 0.9
TYPES = ("workspace", "task", "file", "repo", "tool", "library", "service", "person", "area", "concept", "thing")
MAX_NAME = 80
_FILE = re.compile(r"(?<![\w/.-])((?:[\w.-]+/)+[\w.-]+\.[A-Za-z0-9]{1,8}|[\w-]+\.(?:py|ts|tsx|js|json|md|toml|yaml|yml|css|html|sh|sql|txt))\b")


def norm(name: str) -> str:
    name = re.sub(r"[`\"'“”‘’]", "", name or "").strip().lower()
    return re.sub(r"\s+", " ", name)[:MAX_NAME]


@dataclass
class Entity:
    id: str
    name: str
    type: str
    created_at: float
    last_seen: float
    mentions: int


@dataclass
class Edge:
    id: int
    src: str
    rel: str
    dst: str
    memory_id: str
    valid_from: float
    valid_until: float | None
    contested: bool


def _conn(store: MemoryStore):
    return store._conn


def _entity(r: Any) -> Entity:
    return Entity(id=r["id"], name=r["name"], type=r["type"], created_at=r["created_at"],
                  last_seen=r["last_seen"], mentions=r["mentions"])


def _edge(r: Any) -> Edge:
    return Edge(id=r["id"], src=r["src"], rel=r["rel"], dst=r["dst"], memory_id=r["memory_id"],
                valid_from=r["valid_from"], valid_until=r["valid_until"], contested=bool(r["contested"]))


def get(store: MemoryStore, entity_id: str) -> Entity | None:
    r = _conn(store).execute("SELECT * FROM entities WHERE id = ?", (entity_id,)).fetchone()
    return _entity(r) if r else None


def find(store: MemoryStore, name: str) -> Entity | None:
    """An entity by id, name or alias."""
    r = _conn(store).execute("SELECT entity_id FROM entity_aliases WHERE alias = ?", (norm(name),)).fetchone()
    if r:
        return get(store, r[0])
    return get(store, name.strip())


def aliases(store: MemoryStore, entity_id: str) -> list[str]:
    return [r[0] for r in _conn(store).execute(
        "SELECT alias FROM entity_aliases WHERE entity_id = ? ORDER BY alias", (entity_id,))]


def resolve(store: MemoryStore, name: str, type_: str = "thing",
            settings: MemorySettings | None = None) -> Entity | None:
    """The entity a name refers to, made if it's new."""
    name = (name or "").strip()[:MAX_NAME]
    key = norm(name)
    if len(key) < 2:
        return None
    type_ = type_ if type_ in TYPES else "thing"
    c = _conn(store)
    now = time.time()
    r = c.execute("SELECT entity_id FROM entity_aliases WHERE alias = ?", (key,)).fetchone()
    if r:
        return get(store, r[0])
    vec, model = embedding_for(name, settings) if type_ not in ("file", "task", "workspace") else (None, "")
    if vec is not None:
        best, best_sim = None, 0.0
        for row in c.execute("SELECT id, embedding FROM entities WHERE embedding IS NOT NULL"):
            v = models.from_blob(row["embedding"])
            if v is not None and (sim := models.dot(vec, v)) > best_sim:
                best, best_sim = row["id"], sim
        if best is not None and best_sim >= SAME_ENTITY:
            with _write_lock:
                c.execute("INSERT OR IGNORE INTO entity_aliases (alias, entity_id) VALUES (?, ?)", (key, best))
                c.commit()
            return get(store, best)
    with _write_lock:
        seq = int(c.execute("SELECT COALESCE(MAX(seq), 0) FROM entities").fetchone()[0]) + 1
        eid = f"e-{seq}"
        c.execute(
            "INSERT INTO entities (id, seq, name, type, created_at, last_seen, mentions, embedding, embed_model) "
            "VALUES (?,?,?,?,?,?,0,?,?)",
            (eid, seq, name, type_, now, now, models.to_blob(vec) if vec else None, model if vec else ""),
        )
        c.execute("INSERT OR IGNORE INTO entity_aliases (alias, entity_id) VALUES (?, ?)", (key, eid))
        c.commit()
    return get(store, eid)


def link(store: MemoryStore, memory_id: str, entity_id: str) -> None:
    c = _conn(store)
    with _write_lock:
        cur = c.execute("INSERT OR IGNORE INTO memory_entities (memory_id, entity_id) VALUES (?, ?)",
                        (memory_id, entity_id))
        if cur.rowcount:
            c.execute("UPDATE entities SET mentions = mentions + 1, last_seen = ? WHERE id = ?",
                      (time.time(), entity_id))
        c.commit()


def add_edge(store: MemoryStore, src: str, rel: str, dst: str, memory_id: str, *, contested: bool = False) -> None:
    rel = re.sub(r"\s+", " ", rel or "").strip().lower()[:60]
    if not rel or src == dst:
        return
    c = _conn(store)
    with _write_lock:
        exists = c.execute(
            "SELECT id FROM edges WHERE src = ? AND rel = ? AND dst = ? AND valid_until IS NULL",
            (src, rel, dst)).fetchone()
        if exists is None:
            c.execute("INSERT INTO edges (src, rel, dst, memory_id, valid_from, contested) VALUES (?,?,?,?,?,?)",
                      (src, rel, dst, memory_id, time.time(), int(contested)))
            c.commit()


def free_entities(memory: Memory, source: SourceIn | None) -> list[tuple[str, str]]:
    """(name, type) pairs that cost nothing: the workspace, the task and
    any file paths the memory names."""
    out: list[tuple[str, str]] = []
    ws = memory.scope or (source.project_id if source else "")
    if ws:
        try:
            from agent_knots.storage import project_store
            p = project_store().get(ws)
            out.append(((p.name if p and p.name else ws), "workspace"))
        except Exception:
            out.append((ws, "workspace"))
    if source and source.task_id:
        try:
            from agent_knots.storage import task_store
            t = task_store().get(source.task_id)
            if t is not None and t.title:
                out.append((t.title, "task"))
        except Exception:
            pass
    for m in _FILE.finditer(memory.text()):
        out.append((m.group(1), "file"))
    return out


def record(store: MemoryStore, memory: Memory, source: SourceIn | None, *,
           entities: list[dict] | None = None, relations: list[dict] | None = None,
           settings: MemorySettings | None = None) -> None:
    """Link a saved memory to what it's about, and add its relations."""
    settings = settings or load_settings()
    names: dict[str, Entity] = {}
    pairs = free_entities(memory, source)
    for e in entities or []:
        if isinstance(e, dict) and e.get("name"):
            pairs.append((str(e["name"]), str(e.get("type") or "thing")))
    for r in relations or []:
        if isinstance(r, dict):
            for side in ("from", "to"):
                if r.get(side):
                    pairs.append((str(r[side]), "thing"))
    for name, type_ in pairs:
        if norm(name) in names:
            continue
        ent = resolve(store, name, type_, settings)
        if ent is not None:
            names[norm(name)] = ent
            link(store, memory.id, ent.id)
    contested = memory.state == "conflict"
    for r in relations or []:
        if not isinstance(r, dict):
            continue
        a, b = names.get(norm(str(r.get("from") or ""))), names.get(norm(str(r.get("to") or "")))
        if a and b:
            add_edge(store, a.id, str(r.get("rel") or ""), b.id, memory.id, contested=contested)


def record_safely(store: MemoryStore, memory: Memory, source: SourceIn | None, **kw: Any) -> None:
    """The graph is extra: a failure here never fails a save."""
    try:
        record(store, memory, source, **kw)
    except Exception:
        logger.exception("memory graph update failed for %s", memory.id)


# ── reading ──────────────────────────────────────────────────────────────

def entities_in(store: MemoryStore, text: str) -> list[Entity]:
    """Entities a piece of text names, by alias."""
    t = f" {norm(text)} "
    out = []
    for r in _conn(store).execute("SELECT alias, entity_id FROM entity_aliases"):
        a = r["alias"]
        if len(a) >= 2 and re.search(rf"(?<![\w]){re.escape(a)}(?![\w])", t):
            out.append(r["entity_id"])
    found = []
    for eid in dict.fromkeys(out):
        e = get(store, eid)
        if e is not None:
            found.append(e)
    return found


def memories_for(store: MemoryStore, entity_ids: list[str]) -> list[str]:
    if not entity_ids:
        return []
    marks = ",".join("?" * len(entity_ids))
    return [r[0] for r in _conn(store).execute(
        f"SELECT memory_id, COUNT(*) AS n FROM memory_entities WHERE entity_id IN ({marks}) "
        "GROUP BY memory_id ORDER BY n DESC", entity_ids)]


def neighbours(store: MemoryStore, entity_id: str) -> list[str]:
    return list(dict.fromkeys(
        [r[0] for r in _conn(store).execute(
            "SELECT dst FROM edges WHERE src = ? AND valid_until IS NULL", (entity_id,))]
        + [r[0] for r in _conn(store).execute(
            "SELECT src FROM edges WHERE dst = ? AND valid_until IS NULL", (entity_id,))]))


def search_ids(store: MemoryStore, query: str, limit: int = 30) -> list[str]:
    """Graph search, as search.py's third list: memories about entities
    the query names, then memories one relation away."""
    direct = [e.id for e in entities_in(store, query)]
    if not direct:
        return []
    first = memories_for(store, direct)
    hop = [n for e in direct for n in neighbours(store, e) if n not in direct]
    second = [m for m in memories_for(store, hop) if m not in first]
    return (first + second)[:limit]


def edges_for(store: MemoryStore, entity_ids: list[str], *, include_ended: bool = True) -> list[Edge]:
    if not entity_ids:
        return []
    marks = ",".join("?" * len(entity_ids))
    sql = f"SELECT * FROM edges WHERE (src IN ({marks}) OR dst IN ({marks}))"
    if not include_ended:
        sql += " AND valid_until IS NULL"
    return [_edge(r) for r in _conn(store).execute(sql + " ORDER BY id", [*entity_ids, *entity_ids])]


def list_entities(store: MemoryStore, q: str = "", limit: int = 200) -> list[dict[str, Any]]:
    c = _conn(store)
    if q.strip():
        rows = c.execute(
            "SELECT DISTINCT e.* FROM entities e JOIN entity_aliases a ON a.entity_id = e.id "
            "WHERE a.alias LIKE ? ORDER BY e.mentions DESC LIMIT ?", (f"%{norm(q)}%", limit)).fetchall()
    else:
        rows = c.execute("SELECT * FROM entities ORDER BY mentions DESC, last_seen DESC LIMIT ?", (limit,)).fetchall()
    return [asdict(_entity(r)) for r in rows]


def _hub(store: MemoryStore) -> str:
    """The entity with the most relations (then mentions): where the graph
    view starts when nobody has picked one."""
    r = _conn(store).execute(
        "SELECT e.id, (SELECT COUNT(*) FROM edges x WHERE x.src = e.id OR x.dst = e.id) AS n "
        "FROM entities e ORDER BY n DESC, e.mentions DESC LIMIT 1").fetchone()
    return r[0] if r else ""


def _all_neighbours(store: MemoryStore, entity_id: str) -> list[str]:
    """Current relations first, then ended ones (drawn dashed)."""
    c = _conn(store)
    rows = c.execute(
        "SELECT CASE WHEN src = ? THEN dst ELSE src END, valid_until IS NOT NULL AS ended "
        "FROM edges WHERE src = ? OR dst = ? ORDER BY ended", (entity_id, entity_id, entity_id))
    return list(dict.fromkeys(r[0] for r in rows))


def neighbourhood(store: MemoryStore, center: str | None = None, limit: int = 14) -> dict[str, Any]:
    """Nodes and edges for the graph view: one entity and what it's
    related to, then their relations, up to limit. With no entity picked,
    it starts from the best-connected one. Only connected entities are
    shown, so the picture reads as relations rather than a list."""
    c = _conn(store)
    center = center or _hub(store)
    ids: list[str] = []
    if center:
        ids = [center]
        frontier = [center]
        while frontier and len(ids) < limit:
            nxt: list[str] = []
            for n in frontier:
                for x in _all_neighbours(store, n):
                    if x not in ids and len(ids) < limit:
                        ids.append(x)
                        nxt.append(x)
            frontier = nxt
    nodes = [asdict(e) for i in ids if (e := get(store, i))]
    keep = {n["id"] for n in nodes}
    edges = [asdict(e) for e in edges_for(store, list(keep)) if e.src in keep and e.dst in keep]
    total = int(c.execute("SELECT COUNT(*) FROM entities").fetchone()[0])
    return {"nodes": nodes, "edges": edges, "total": total, "center": center}


def detail(store: MemoryStore, entity_id: str) -> dict[str, Any] | None:
    e = get(store, entity_id)
    if e is None:
        return None
    names = {x["id"]: x["name"] for x in list_entities(store, limit=100000)}
    rels = [{**asdict(x), "src_name": names.get(x.src, x.src), "dst_name": names.get(x.dst, x.dst)}
            for x in edges_for(store, [e.id])]
    mids = memories_for(store, [e.id])
    mems = store.get_many(mids)
    return {"entity": asdict(e), "aliases": aliases(store, e.id), "relations": rels,
            "memories": [mems[m].to_dict() for m in mids if m in mems and mems[m].state != "superseded"]}


def about_text(store: MemoryStore, name: str) -> str:
    """What memory knows about one thing, for the memory_about tool."""
    e = find(store, name)
    if e is None:
        hits = entities_in(store, name)
        e = hits[0] if hits else None
    if e is None:
        return f"Memory knows nothing about {name!r} yet. Try search_memory."
    d = detail(store, e.id)
    assert d is not None
    lines = [f"{e.name} ({e.type}, in {e.mentions} memories)"]
    other = [a for a in d["aliases"] if a != norm(e.name)]
    if other:
        lines.append("Also called: " + ", ".join(other))
    if d["relations"]:
        lines.append("\nRelations:")
        for r in d["relations"][:30]:
            when = ""
            if r["valid_until"]:
                when = f" (no longer true since {time.strftime('%Y-%m-%d', time.localtime(r['valid_until']))})"
            elif r["contested"]:
                when = " (may have changed recently)"
            lines.append(f"- {r['src_name']} {r['rel']} {r['dst_name']}{when}")
    in_use = [m for m in d["memories"] if m["in_use"]]
    if in_use:
        lines.append("\nMemories about it (open one with recall_memory):")
        lines += [f"- [{m['id']}] {m['hint']}" for m in in_use[:15]]
    return "\n".join(lines)


# ── changing ─────────────────────────────────────────────────────────────

def merge(store: MemoryStore, entity_id: str, into: str) -> Entity:
    """Fold one entity into another: its aliases, links and edges move."""
    a, b = get(store, entity_id), get(store, into)
    if a is None or b is None:
        raise LookupError(entity_id if a is None else into)
    if a.id == b.id:
        raise ValueError("Pick a different entity to merge into")
    c = _conn(store)
    with _write_lock:
        c.execute("UPDATE entity_aliases SET entity_id = ? WHERE entity_id = ?", (b.id, a.id))
        c.execute("UPDATE OR IGNORE memory_entities SET entity_id = ? WHERE entity_id = ?", (b.id, a.id))
        c.execute("DELETE FROM memory_entities WHERE entity_id = ?", (a.id,))
        c.execute("UPDATE edges SET src = ? WHERE src = ?", (b.id, a.id))
        c.execute("UPDATE edges SET dst = ? WHERE dst = ?", (b.id, a.id))
        c.execute("DELETE FROM edges WHERE src = dst")
        c.execute("UPDATE entities SET mentions = mentions + ? WHERE id = ?", (a.mentions, b.id))
        c.execute("DELETE FROM entities WHERE id = ?", (a.id,))
        c.commit()
    out = get(store, b.id)
    assert out is not None
    return out


def rename(store: MemoryStore, entity_id: str, name: str) -> Entity:
    name = name.strip()[:MAX_NAME]
    if not name:
        raise ValueError("A name can't be empty")
    e = get(store, entity_id)
    if e is None:
        raise LookupError(entity_id)
    c = _conn(store)
    with _write_lock:
        c.execute("UPDATE entities SET name = ? WHERE id = ?", (name, e.id))
        c.execute("INSERT OR REPLACE INTO entity_aliases (alias, entity_id) VALUES (?, ?)", (norm(name), e.id))
        c.commit()
    out = get(store, e.id)
    assert out is not None
    return out
