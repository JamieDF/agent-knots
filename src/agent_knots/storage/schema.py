"""SQLite schema for agent-knots structured state."""

from __future__ import annotations

SCHEMA_VERSION = 8

DDL = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id          TEXT PRIMARY KEY,
    status      TEXT NOT NULL,
    project     TEXT NOT NULL DEFAULT '',
    assigned_to TEXT NOT NULL DEFAULT '',
    updated_at  REAL NOT NULL,
    data        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project);
CREATE INDEX IF NOT EXISTS idx_tasks_updated ON tasks(updated_at DESC);

CREATE TABLE IF NOT EXISTS projects (
    id          TEXT PRIMARY KEY,
    archived    INTEGER NOT NULL DEFAULT 0,
    updated_at  REAL NOT NULL,
    data        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_projects_archived ON projects(archived);

CREATE TABLE IF NOT EXISTS wastebin (
    session_id  TEXT PRIMARY KEY,
    task_id     TEXT,
    project_id  TEXT,
    stopped_at  REAL NOT NULL,
    data        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_wastebin_stopped ON wastebin(stopped_at DESC);
CREATE INDEX IF NOT EXISTS idx_wastebin_task ON wastebin(task_id);

CREATE TABLE IF NOT EXISTS usage (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp   REAL NOT NULL,
    session_id  TEXT NOT NULL DEFAULT '',
    model       TEXT NOT NULL DEFAULT '',
    task_id     TEXT,
    tokens      INTEGER NOT NULL DEFAULT 0,
    cost_usd    REAL NOT NULL DEFAULT 0.0
);

CREATE INDEX IF NOT EXISTS idx_usage_timestamp ON usage(timestamp);

CREATE TABLE IF NOT EXISTS config (
    key   TEXT PRIMARY KEY,
    data  TEXT NOT NULL
);

-- One row per agent session, written when it starts and kept up to date
-- while it runs. state is 'live' until stop() (or startup recovery) marks
-- it 'ended'. data holds the metadata snapshot (name, model, branch, ...).
CREATE TABLE IF NOT EXISTS sessions (
    id          TEXT PRIMARY KEY,
    parent_id   TEXT,
    task_id     TEXT,
    project_id  TEXT,
    state       TEXT NOT NULL,
    started_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    ended_at    REAL,
    data        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sessions_state ON sessions(state);
CREATE INDEX IF NOT EXISTS idx_sessions_task ON sessions(task_id);
CREATE INDEX IF NOT EXISTS idx_sessions_parent ON sessions(parent_id);

-- Every event a session broadcasts, in order. The transcript that
-- survives restarts; replayed for stopped and interrupted sessions.
CREATE TABLE IF NOT EXISTS session_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  TEXT NOT NULL,
    ts          REAL NOT NULL,
    type        TEXT NOT NULL,
    data        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_session_events_session ON session_events(session_id, id);

-- The model-facing conversation (Strands agent.messages) as of the end
-- of the session's last turn. What lets a session — the lead in
-- particular — be resumed after a restart with its context intact.
CREATE TABLE IF NOT EXISTS session_messages (
    session_id  TEXT PRIMARY KEY,
    updated_at  REAL NOT NULL,
    data        TEXT NOT NULL
);

-- Memory (memory/store.py). A memory is a short summary and key points,
-- never a transcript. scope is '' for everywhere or a workspace id.
-- state: active, held (waiting for approval before use), conflict,
-- superseded or archived. approved is separate from state: most memories
-- are in use before anyone approves them.
CREATE TABLE IF NOT EXISTS memories (
    id            TEXT PRIMARY KEY,
    seq           INTEGER NOT NULL,
    hint          TEXT NOT NULL,
    summary       TEXT NOT NULL DEFAULT '',
    points        TEXT NOT NULL DEFAULT '[]',
    kind          TEXT NOT NULL DEFAULT 'fact',
    scope         TEXT NOT NULL DEFAULT '',
    state         TEXT NOT NULL DEFAULT 'active',
    approved      INTEGER NOT NULL DEFAULT 0,
    pinned        INTEGER NOT NULL DEFAULT 0,
    confidence    REAL NOT NULL DEFAULT 0.5,
    evidence      INTEGER NOT NULL DEFAULT 1,
    hinted        INTEGER NOT NULL DEFAULT 0,
    opened        INTEGER NOT NULL DEFAULT 0,
    last_used     REAL,
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL,
    valid_from    REAL NOT NULL,
    superseded_at REAL,
    superseded_by TEXT,
    reason        TEXT NOT NULL DEFAULT '',
    embedding     BLOB,
    embed_model   TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_memories_state ON memories(state);
CREATE INDEX IF NOT EXISTS idx_memories_scope ON memories(scope);

-- Every earlier text of a memory, for its history and Restore.
CREATE TABLE IF NOT EXISTS memory_versions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    memory_id  TEXT NOT NULL,
    ts         REAL NOT NULL,
    how        TEXT NOT NULL,
    data       TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_memory_versions ON memory_versions(memory_id, id);

-- The audit trail: where a memory was first seen, then each session that
-- backed it up. who is 'you', 'curator' or 'agent:<name>'.
CREATE TABLE IF NOT EXISTS memory_sources (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    memory_id   TEXT NOT NULL,
    ts          REAL NOT NULL,
    kind        TEXT NOT NULL,
    who         TEXT NOT NULL DEFAULT '',
    session_id  TEXT NOT NULL DEFAULT '',
    task_id     TEXT NOT NULL DEFAULT '',
    project_id  TEXT NOT NULL DEFAULT '',
    label       TEXT NOT NULL DEFAULT '',
    quote       TEXT NOT NULL DEFAULT '',
    event_from  INTEGER,
    event_to    INTEGER
);

CREATE INDEX IF NOT EXISTS idx_memory_sources ON memory_sources(memory_id, id);

-- Each time a memory was hinted to a session or opened by one.
CREATE TABLE IF NOT EXISTS memory_uses (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    memory_id   TEXT NOT NULL,
    session_id  TEXT NOT NULL,
    ts          REAL NOT NULL,
    how         TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_memory_uses ON memory_uses(memory_id, id);
CREATE INDEX IF NOT EXISTS idx_memory_uses_ts ON memory_uses(ts);

-- Keyword search over memories (kept in step by memory/store.py).
CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
    memory_id UNINDEXED, hint, summary, points, tokenize='porter unicode61'
);

-- The curator's place in each session's transcript: the id of the last
-- session_events row it has read.
CREATE TABLE IF NOT EXISTS memory_cursors (
    session_id  TEXT PRIMARY KEY,
    last_event  INTEGER NOT NULL,
    read_at     REAL NOT NULL
);

-- An unclear contradiction between an established memory (old_id) and a
-- newer one (new_id). It settles once the new way is seen in `needed`
-- sessions on different days, or the old way is seen again first.
CREATE TABLE IF NOT EXISTS memory_conflicts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    old_id      TEXT NOT NULL,
    new_id      TEXT NOT NULL,
    opened_at   REAL NOT NULL,
    needed      INTEGER NOT NULL,
    seen        TEXT NOT NULL DEFAULT '[]',
    state       TEXT NOT NULL DEFAULT 'open',
    outcome     TEXT NOT NULL DEFAULT '',
    settled_at  REAL
);

CREATE INDEX IF NOT EXISTS idx_memory_conflicts_state ON memory_conflicts(state);

-- What the curator (and, later, the tidy pass and prompt review) did:
-- one row a pass, with the changes and how to undo them.
CREATE TABLE IF NOT EXISTS memory_activity (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          REAL NOT NULL,
    kind        TEXT NOT NULL,
    title       TEXT NOT NULL,
    detail      TEXT NOT NULL DEFAULT '',
    items       TEXT NOT NULL DEFAULT '[]',
    undo        TEXT NOT NULL DEFAULT '[]',
    undone_at   REAL
);

-- The knowledge graph (memory/graph.py): things memories are about, and
-- dated relations between them. Entities come free (workspaces, tasks,
-- files a memory names) or from the curator's reply; an edge is no
-- longer true once valid_until is set, and contested while the memory
-- behind it is in an unsettled conflict.
CREATE TABLE IF NOT EXISTS entities (
    id          TEXT PRIMARY KEY,
    seq         INTEGER NOT NULL,
    name        TEXT NOT NULL,
    type        TEXT NOT NULL DEFAULT 'thing',
    created_at  REAL NOT NULL,
    last_seen   REAL NOT NULL,
    mentions    INTEGER NOT NULL DEFAULT 1,
    embedding   BLOB,
    embed_model TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS entity_aliases (
    alias       TEXT PRIMARY KEY,
    entity_id   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_entity_aliases ON entity_aliases(entity_id);

CREATE TABLE IF NOT EXISTS memory_entities (
    memory_id   TEXT NOT NULL,
    entity_id   TEXT NOT NULL,
    PRIMARY KEY (memory_id, entity_id)
);

CREATE INDEX IF NOT EXISTS idx_memory_entities_entity ON memory_entities(entity_id);

CREATE TABLE IF NOT EXISTS edges (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    src         TEXT NOT NULL,
    rel         TEXT NOT NULL,
    dst         TEXT NOT NULL,
    memory_id   TEXT NOT NULL DEFAULT '',
    valid_from  REAL NOT NULL,
    valid_until REAL,
    contested   INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src);
CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst);
CREATE INDEX IF NOT EXISTS idx_edges_memory ON edges(memory_id);
"""
