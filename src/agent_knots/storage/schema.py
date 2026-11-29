"""SQLite schema for agent-knots structured state."""

from __future__ import annotations

SCHEMA_VERSION = 5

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
"""
