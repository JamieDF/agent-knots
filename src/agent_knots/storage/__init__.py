"""Central store factories."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_knots.config import db_path
from agent_knots.storage.db import close_connection

if TYPE_CHECKING:
    from agent_knots.knowledge.store import KnowledgeStore
    from agent_knots.memory.store import MemoryStore
    from agent_knots.project.store import ProjectStore
    from agent_knots.scheduler.store import RoutineStore
    from agent_knots.session.persist import SessionRecorder
    from agent_knots.task.store import TaskStore
    from agent_knots.wastebin import WastebinStore

_task_store: TaskStore | None = None
_project_store: ProjectStore | None = None
_wastebin_store: WastebinStore | None = None
_session_recorder: SessionRecorder | None = None
_memory_store: MemoryStore | None = None
_knowledge_store: KnowledgeStore | None = None
_routine_store: RoutineStore | None = None


def task_store() -> TaskStore:
    """Return the shared TaskStore."""
    global _task_store
    from agent_knots.task.store import TaskStore

    if _task_store is None:
        _task_store = TaskStore(db_path())
    return _task_store


def project_store() -> ProjectStore:
    """Return the shared ProjectStore."""
    global _project_store
    from agent_knots.project.store import ProjectStore

    if _project_store is None:
        _project_store = ProjectStore(db_path())
    return _project_store


def wastebin_store() -> WastebinStore:
    """Return the shared WastebinStore."""
    global _wastebin_store
    from agent_knots.wastebin import WastebinStore

    if _wastebin_store is None:
        _wastebin_store = WastebinStore(db_path())
    return _wastebin_store


def session_recorder() -> SessionRecorder:
    """Return the shared SessionRecorder (batched session/event writes)."""
    global _session_recorder
    from agent_knots.session.persist import SessionRecorder

    if _session_recorder is None:
        _session_recorder = SessionRecorder(db_path())
    return _session_recorder


def memory_store() -> MemoryStore:
    """Return the shared MemoryStore."""
    global _memory_store
    from agent_knots.memory.store import MemoryStore

    if _memory_store is None:
        _memory_store = MemoryStore(db_path())
    return _memory_store


def knowledge_store() -> KnowledgeStore:
    """Return the shared KnowledgeStore."""
    global _knowledge_store
    from agent_knots.knowledge.store import KnowledgeStore

    if _knowledge_store is None:
        _knowledge_store = KnowledgeStore(db_path())
    return _knowledge_store


def routine_store() -> RoutineStore:
    """Return the shared RoutineStore."""
    global _routine_store
    from agent_knots.scheduler.store import RoutineStore

    if _routine_store is None:
        _routine_store = RoutineStore(db_path())
    return _routine_store


def reset_stores() -> None:
    """Clear cached store instances and close the DB connection (tests only)."""
    global _task_store, _project_store, _wastebin_store, _session_recorder, _memory_store
    global _knowledge_store, _routine_store
    if _session_recorder is not None:
        _session_recorder.close()
        _session_recorder = None
    _task_store = None
    _project_store = None
    _wastebin_store = None
    _memory_store = None
    _knowledge_store = None
    _routine_store = None
    close_connection()
