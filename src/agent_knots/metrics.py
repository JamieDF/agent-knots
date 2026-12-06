"""Run metrics: one row per model call and per tool call, in state.db.

Where the time and tokens of agent runs go, by role (lead, worker, the
workflow roles, reviewers), by model and by session. Cost is worked out
only for models with a price in Settings → Models, since agent-knots is
meant to run on local models as much as hosted ones: for those, time and
tokens are what matter.

Rows are written from the session hooks (hooks.py) as calls finish. A
failure to write never breaks a run.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from agent_knots.config import db_path
from agent_knots.storage.db import get_connection
from agent_knots.storage.db import lock as db_lock

_write_lock = db_lock  # the shared connection's lock

# How long rows are kept. Pruned on write, at most once an hour.
KEEP_DAYS = 90
_last_prune = 0.0


@dataclass
class ModelCall:
    session_id: str = ""
    task_id: str = ""
    role: str = ""
    model: str = ""
    # "turn" (the agent's own call) or "compaction" (a summary).
    kind: str = "turn"
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    ms: int = 0
    ok: bool = True
    cost_usd: float = 0.0


@dataclass
class ToolCall:
    session_id: str = ""
    role: str = ""
    tool: str = ""
    ms: int = 0
    output_chars: int = 0
    cut: bool = False
    ok: bool = True


def role_label(session: Any) -> str:
    """The role a session's calls are counted under."""
    role = getattr(session, "role", "") or ""
    if role:
        return role
    if getattr(session, "advisory", False):
        return "reviewer"
    if getattr(session, "parent_id", None):
        return "worker"
    return getattr(session, "mode", "") or "agent"


def _prune(conn) -> None:
    global _last_prune
    now = time.time()
    if now - _last_prune < 3600:
        return
    _last_prune = now
    cutoff = now - KEEP_DAYS * 86400
    conn.execute("DELETE FROM model_calls WHERE ts < ?", (cutoff,))
    conn.execute("DELETE FROM tool_calls WHERE ts < ?", (cutoff,))


def record_model_call(c: ModelCall, ts: float | None = None) -> None:
    try:
        conn = get_connection(db_path())
        with _write_lock:
            conn.execute(
                "INSERT INTO model_calls (ts, session_id, task_id, role, model, kind, input_tokens,"
                " output_tokens, cached_tokens, ms, ok, cost_usd)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (ts or time.time(), c.session_id, c.task_id or "", c.role, c.model, c.kind,
                 int(c.input_tokens), int(c.output_tokens), int(c.cached_tokens), int(c.ms),
                 1 if c.ok else 0, float(c.cost_usd)),
            )
            _prune(conn)
            conn.commit()
    except Exception:
        pass


def record_tool_call(c: ToolCall, ts: float | None = None) -> None:
    try:
        conn = get_connection(db_path())
        with _write_lock:
            conn.execute(
                "INSERT INTO tool_calls (ts, session_id, role, tool, ms, output_chars, cut, ok)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (ts or time.time(), c.session_id, c.role, c.tool, int(c.ms), int(c.output_chars),
                 1 if c.cut else 0, 1 if c.ok else 0),
            )
            conn.commit()
    except Exception:
        pass


_GROUPS = {"role": "role", "model": "model", "session": "session_id", "kind": "kind"}


def summary(since: float, group: str = "role", session_id: str = "") -> dict[str, Any]:
    """Totals since a time, grouped by role, model or session.

    Each group has model calls, tokens in, out and cached, model time,
    tool calls, tool time, tool output size and cuts, and cost (only
    from models with a price). ``session_id`` narrows it to one session."""
    col = _GROUPS.get(group, "role")
    conn = get_connection(db_path())
    where, args = "ts >= ?", [since]
    if session_id:
        where += " AND session_id = ?"
        args.append(session_id)
    rows: dict[str, dict[str, Any]] = {}

    def row(key: str) -> dict[str, Any]:
        return rows.setdefault(key, {
            "key": key, "calls": 0, "failed": 0, "input_tokens": 0, "output_tokens": 0,
            "cached_tokens": 0, "model_ms": 0, "max_input_tokens": 0, "compactions": 0,
            "cost_usd": 0.0, "tool_calls": 0, "tool_ms": 0, "tool_output_chars": 0, "tool_cuts": 0,
            "sessions": 0,
        })

    for r in conn.execute(
        f"SELECT {col} AS k, COUNT(*), SUM(1 - ok), SUM(input_tokens), SUM(output_tokens),"
        " SUM(cached_tokens), SUM(ms), MAX(input_tokens), SUM(kind = 'compaction'), SUM(cost_usd),"
        f" COUNT(DISTINCT session_id) FROM model_calls WHERE {where} GROUP BY k", args,
    ).fetchall():
        g = row(r[0] or "")
        (g["calls"], g["failed"], g["input_tokens"], g["output_tokens"], g["cached_tokens"],
         g["model_ms"], g["max_input_tokens"], g["compactions"], g["cost_usd"], g["sessions"]) = (
            int(r[1] or 0), int(r[2] or 0), int(r[3] or 0), int(r[4] or 0), int(r[5] or 0),
            int(r[6] or 0), int(r[7] or 0), int(r[8] or 0), float(r[9] or 0.0), int(r[10] or 0))
    if col in ("role", "session_id"):
        for r in conn.execute(
            f"SELECT {col} AS k, COUNT(*), SUM(ms), SUM(output_chars), SUM(cut)"
            f" FROM tool_calls WHERE {where} GROUP BY k", args,
        ).fetchall():
            g = row(r[0] or "")
            g["tool_calls"], g["tool_ms"], g["tool_output_chars"], g["tool_cuts"] = (
                int(r[1] or 0), int(r[2] or 0), int(r[3] or 0), int(r[4] or 0))
    groups = sorted(rows.values(), key=lambda g: g["input_tokens"] + g["output_tokens"], reverse=True)
    total = {k: sum(g[k] for g in groups) for k in groups[0] if k != "key"} if groups else {}
    if total:
        total["key"] = "all"
        total["max_input_tokens"] = max(g["max_input_tokens"] for g in groups)
    tools = [
        {"tool": r[0], "calls": int(r[1] or 0), "ms": int(r[2] or 0),
         "output_chars": int(r[3] or 0), "cuts": int(r[4] or 0)}
        for r in conn.execute(
            "SELECT tool, COUNT(*), SUM(ms), SUM(output_chars), SUM(cut) FROM tool_calls"
            f" WHERE {where} GROUP BY tool ORDER BY SUM(output_chars) DESC LIMIT 12", args,
        ).fetchall()
    ]
    return {"since": since, "group": group, "groups": groups, "total": total, "tools": tools}
