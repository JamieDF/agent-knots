"""SQLite-backed store for routines and routine run history."""

from __future__ import annotations

import json
import time
from pathlib import Path

from agent_knots.scheduler.cron import next_cron_time, validate_cron
from agent_knots.scheduler.models import (
    AGENT_MODES,
    DELIVERY_TARGETS,
    TRIGGER_KINDS,
    Routine,
    RoutineRun,
)
from agent_knots.storage.db import get_connection, serialised


def compute_next_run(routine: Routine, *, after: float | None = None) -> float | None:
    """Calculate the next scheduled firing timestamp for a routine, or
    None if disabled or already past a one-shot time."""
    if not routine.enabled:
        return None
    now = time.time() if after is None else float(after)
    if routine.trigger_kind == "cron":
        return next_cron_time(routine.cron_expr, after=now)
    if routine.trigger_kind == "once":
        if routine.run_at is None:
            return None
        return routine.run_at if routine.run_at > now else None
    if routine.trigger_kind == "git_poll":
        interval_s = max(1, routine.poll_interval_minutes) * 60
        base = routine.last_run_at if routine.last_run_at and routine.last_run_at > now - interval_s else now
        return base + interval_s
    return None


def validate_routine(routine: Routine) -> None:
    """Validate routine configuration before saving; raises ValueError."""
    if not routine.name.strip():
        raise ValueError("Routine name is required.")
    if routine.trigger_kind not in TRIGGER_KINDS:
        raise ValueError(f"trigger_kind must be one of {', '.join(TRIGGER_KINDS)}")
    if routine.agent_mode not in AGENT_MODES:
        raise ValueError(f"agent_mode must be one of {', '.join(AGENT_MODES)}")
    if routine.delivery not in DELIVERY_TARGETS:
        raise ValueError(f"delivery must be one of {', '.join(DELIVERY_TARGETS)}")
    if routine.trigger_kind == "cron":
        routine.cron_expr = validate_cron(routine.cron_expr)
    elif routine.trigger_kind == "once":
        if routine.run_at is None:
            raise ValueError("One-shot routines require a scheduled run_at timestamp.")
    elif routine.trigger_kind == "git_poll":
        if not routine.project_id:
            raise ValueError("Git-poll routines must belong to a workspace.")
        routine.poll_interval_minutes = max(1, int(routine.poll_interval_minutes))

    if not routine.command.strip() and routine.agent_mode == "none":
        raise ValueError("A routine needs either a shell command, an agent step, or both.")
    if routine.agent_mode != "none" and not routine.prompt.strip() and not routine.command.strip():
        raise ValueError("Provide a prompt for the agent step (or a command whose output it should review).")


@serialised
class RoutineStore:
    def __init__(self, db_path: Path) -> None:
        self._conn = get_connection(db_path)

    def create(self, routine: Routine) -> Routine:
        validate_routine(routine)
        now = time.time()
        routine.created_at = routine.created_at or now
        routine.updated_at = now
        if routine.next_run_at is None and routine.enabled:
            if routine.trigger_kind == "once" and routine.run_at is not None:
                routine.next_run_at = routine.run_at
            else:
                routine.next_run_at = compute_next_run(routine, after=now)
        self._conn.execute(
            "INSERT INTO routines (id, project_id, enabled, next_run_at, updated_at, data) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                routine.id,
                routine.project_id,
                1 if routine.enabled else 0,
                routine.next_run_at,
                routine.updated_at,
                json.dumps(routine.to_dict()),
            ),
        )
        self._conn.commit()
        return routine

    def get(self, routine_id: str) -> Routine | None:
        row = self._conn.execute(
            "SELECT data FROM routines WHERE id = ?", (routine_id,),
        ).fetchone()
        if row is None:
            return None
        return Routine.from_dict(json.loads(row["data"]))

    def list(self, *, project_id: str | None = None) -> list[Routine]:
        if project_id:
            rows = self._conn.execute(
                "SELECT data FROM routines WHERE project_id = ? ORDER BY updated_at DESC",
                (project_id,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT data FROM routines ORDER BY updated_at DESC",
            ).fetchall()
        return [Routine.from_dict(json.loads(r["data"])) for r in rows]

    def save(self, routine: Routine) -> Routine:
        validate_routine(routine)
        routine.updated_at = time.time()
        self._conn.execute(
            "UPDATE routines SET project_id = ?, enabled = ?, next_run_at = ?, updated_at = ?, data = ? "
            "WHERE id = ?",
            (
                routine.project_id,
                1 if routine.enabled else 0,
                routine.next_run_at,
                routine.updated_at,
                json.dumps(routine.to_dict()),
                routine.id,
            ),
        )
        self._conn.commit()
        return routine

    def delete(self, routine_id: str) -> bool:
        cur = self._conn.execute("DELETE FROM routines WHERE id = ?", (routine_id,))
        self._conn.execute("DELETE FROM routine_runs WHERE routine_id = ?", (routine_id,))
        self._conn.commit()
        return cur.rowcount > 0

    def due(self, now: float | None = None) -> list[Routine]:
        ts = time.time() if now is None else float(now)
        rows = self._conn.execute(
            "SELECT data FROM routines WHERE enabled = 1 AND next_run_at IS NOT NULL AND next_run_at <= ? "
            "ORDER BY next_run_at ASC",
            (ts,),
        ).fetchall()
        return [Routine.from_dict(json.loads(r["data"])) for r in rows]

    # ── run history ──────────────────────────────────────────────────────

    def record_run(self, run: RoutineRun) -> RoutineRun:
        self._conn.execute(
            "INSERT INTO routine_runs (id, routine_id, started_at, status, data) "
            "VALUES (?, ?, ?, ?, ?)",
            (run.id, run.routine_id, run.started_at, run.status, json.dumps(run.to_dict())),
        )
        self._conn.commit()
        return run

    def update_run(self, run: RoutineRun) -> RoutineRun:
        self._conn.execute(
            "UPDATE routine_runs SET status = ?, data = ? WHERE id = ?",
            (run.status, json.dumps(run.to_dict()), run.id),
        )
        self._conn.commit()
        return run

    def list_runs(self, routine_id: str, *, limit: int = 30) -> list[RoutineRun]:
        rows = self._conn.execute(
            "SELECT data FROM routine_runs WHERE routine_id = ? ORDER BY started_at DESC LIMIT ?",
            (routine_id, max(1, min(limit, 200))),
        ).fetchall()
        return [RoutineRun.from_dict(json.loads(r["data"])) for r in rows]
