"""SQLite connection lifecycle for agent-knots state.db."""

from __future__ import annotations

import functools
import sqlite3
import threading
from pathlib import Path
from typing import Any

from agent_knots.storage.schema import DDL, SCHEMA_VERSION

_connection: SharedConnection | None = None
_connection_path: Path | None = None

# Every thread shares the one connection above, and agents call tools in
# parallel. A sqlite3 connection isn't safe to use from two threads at once
# (InterfaceError "bad parameter or other API misuse", rows read back as the
# wrong type), and one thread's commit would also commit another's half-done
# writes. So the connection takes this lock for each call, and a store that
# reads, changes and writes back holds it for the whole step. One lock for
# every store, since separate locks per store don't keep them apart.
lock = threading.RLock()


class _Rows:
    """A query's rows, fetched while the lock was held, so reading them
    later never touches the connection."""

    def __init__(self, cur: sqlite3.Cursor) -> None:
        self._rows = cur.fetchall() if cur.description is not None else []
        self._at = 0
        self.rowcount = cur.rowcount
        self.lastrowid = cur.lastrowid
        self.description = cur.description

    def fetchone(self) -> Any:
        if self._at >= len(self._rows):
            return None
        self._at += 1
        return self._rows[self._at - 1]

    def fetchmany(self, size: int = 1) -> list[Any]:
        out = self._rows[self._at:self._at + size]
        self._at += len(out)
        return out

    def fetchall(self) -> list[Any]:
        out = self._rows[self._at:]
        self._at = len(self._rows)
        return out

    def __iter__(self):
        return iter(self.fetchall())


class SharedConnection:
    """The one sqlite3 connection every thread uses, with each call made
    under `lock`. ``with conn:`` holds the lock for the whole transaction."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def execute(self, sql: str, params: Any = ()) -> _Rows:
        with lock:
            return _Rows(self._conn.execute(sql, params))

    def executemany(self, sql: str, params: Any) -> _Rows:
        with lock:
            return _Rows(self._conn.executemany(sql, params))

    def executescript(self, script: str) -> None:
        with lock:
            self._conn.executescript(script)

    def commit(self) -> None:
        with lock:
            self._conn.commit()

    def rollback(self) -> None:
        with lock:
            self._conn.rollback()

    def close(self) -> None:
        with lock:
            self._conn.close()

    def __enter__(self) -> SharedConnection:
        lock.acquire()
        try:
            self._conn.__enter__()
        except BaseException:
            lock.release()
            raise
        return self

    def __exit__(self, *exc: Any) -> Any:
        try:
            return self._conn.__exit__(*exc)
        finally:
            lock.release()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


def locked(fn: Any) -> Any:
    """Run fn under `lock`."""

    @functools.wraps(fn)
    def run(*args: Any, **kwargs: Any) -> Any:
        with lock:
            return fn(*args, **kwargs)

    return run


def serialised(cls: type) -> type:
    """Run every public method of cls under `lock`."""
    for name, fn in list(vars(cls).items()):
        if name.startswith("_") or not callable(fn) or isinstance(fn, (staticmethod, classmethod)):
            continue
        setattr(cls, name, locked(fn))
    return cls


def get_connection(db_path: Path) -> SharedConnection:
    """Return a module-level connection for db_path, creating schema if needed."""
    with lock:
        return _get_connection(db_path)


def _get_connection(db_path: Path) -> SharedConnection:
    global _connection, _connection_path
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    if _connection is not None and _connection_path == db_path:
        return _connection

    if _connection is not None:
        _connection.close()
        _connection = None
        _connection_path = None

    raw = sqlite3.connect(str(db_path), check_same_thread=False)
    raw.row_factory = sqlite3.Row
    raw.execute("PRAGMA journal_mode=WAL")
    raw.executescript(DDL)
    version = schema_version(raw)
    if version is None or version < SCHEMA_VERSION:
        set_schema_version(raw, SCHEMA_VERSION)
    raw.commit()
    conn = SharedConnection(raw)
    _connection = conn
    _connection_path = db_path
    return conn


def schema_version(conn: Any) -> int | None:
    """Return the stored schema version, or None if unset."""
    row = conn.execute("SELECT version FROM schema_version LIMIT 1").fetchone()
    if row is None:
        return None
    return int(row[0])


def set_schema_version(conn: Any, version: int) -> None:
    conn.execute("DELETE FROM schema_version")
    conn.execute("INSERT INTO schema_version (version) VALUES (?)", (version,))
    conn.commit()


def close_connection() -> None:
    """Close the module-level connection (tests only)."""
    with lock:
        _close()


def _close() -> None:
    global _connection, _connection_path
    if _connection is not None:
        _connection.close()
        _connection = None
        _connection_path = None


def current_schema_version() -> int:
    return SCHEMA_VERSION
