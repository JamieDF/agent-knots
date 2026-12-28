"""Data models for scheduled routines and run records."""

from __future__ import annotations

import secrets
import time
from dataclasses import asdict, dataclass, field
from typing import Any

TRIGGER_KINDS = ("cron", "once", "git_poll")
AGENT_MODES = ("none", "read_only", "worktree", "custom")
DELIVERY_TARGETS = ("lead", "memory", "both", "log_only")
RUN_STATUSES = ("running", "ok", "error", "skipped")

# Safe read-only toolset for routines running in `read_only` mode (never edits files or runs shell).
READ_ONLY_TOOLS: tuple[str, ...] = (
    "read_file",
    "list_dir",
    "git_log",
    "git_diff",
    "list_workspaces",
    "think",
    "calculator",
    "read_task",
    "list_tasks",
    "search_memory",
    "recall_memory",
    "list_kb",
    "search_kb",
    "read_kb",
)

# Tools that require write/worktree isolation when selected in `custom` mode.
WRITE_TOOLS: frozenset[str] = frozenset({"editor", "shell", "editor_tool", "shell_tool"})

# Full catalog surfaced to the UI's "Custom tools" picker.
ALL_CONFIGURABLE_TOOLS: tuple[dict[str, str], ...] = (
    {"name": "read_file", "group": "Repo (read-only)", "label": "Read files"},
    {"name": "list_dir", "group": "Repo (read-only)", "label": "List directories"},
    {"name": "git_log", "group": "Repo (read-only)", "label": "Git log"},
    {"name": "git_diff", "group": "Repo (read-only)", "label": "Git diff"},
    {"name": "list_workspaces", "group": "Repo (read-only)", "label": "List workspaces"},
    {"name": "editor", "group": "Repo (write · worktree)", "label": "Edit files"},
    {"name": "shell", "group": "Repo (write · worktree)", "label": "Run shell commands"},
    {"name": "read_task", "group": "Tasks", "label": "Read tasks"},
    {"name": "list_tasks", "group": "Tasks", "label": "List tasks"},
    {"name": "create_task", "group": "Tasks", "label": "Create tasks"},
    {"name": "update_task", "group": "Tasks", "label": "Update tasks"},
    {"name": "log_progress", "group": "Tasks", "label": "Log task progress"},
    {"name": "search_memory", "group": "Memory & Knowledge", "label": "Search memory"},
    {"name": "recall_memory", "group": "Memory & Knowledge", "label": "Recall memory"},
    {"name": "remember", "group": "Memory & Knowledge", "label": "Save memories"},
    {"name": "list_kb", "group": "Memory & Knowledge", "label": "List knowledge bases"},
    {"name": "search_kb", "group": "Memory & Knowledge", "label": "Search knowledge"},
    {"name": "read_kb", "group": "Memory & Knowledge", "label": "Read knowledge"},
    {"name": "think", "group": "General", "label": "Think"},
    {"name": "calculator", "group": "General", "label": "Calculator"},
)


def new_routine_id() -> str:
    return f"rt-{secrets.token_hex(4)}"


def new_run_id() -> str:
    return f"run-{secrets.token_hex(5)}"


@dataclass
class Routine:
    id: str
    name: str
    description: str = ""
    # "" = global (All workspaces); otherwise a workspace id.
    project_id: str = ""
    enabled: bool = True

    # Trigger configuration
    trigger_kind: str = "cron"          # cron | once | git_poll
    cron_expr: str = "0 9 * * *"        # 5-field cron (when trigger_kind == "cron")
    run_at: float | None = None         # Unix timestamp (when trigger_kind == "once")
    poll_interval_minutes: int = 15     # Interval in minutes (when trigger_kind == "git_poll")
    git_branch: str = ""                # Branch to watch ("" = workspace default / HEAD)
    git_remote: bool = False            # True = poll origin via `git ls-remote`

    # Optional shell command step (runs before or instead of agent step)
    command: str = ""
    command_timeout_s: int = 120

    # Fully adjustable agent step configuration
    agent_mode: str = "read_only"       # none | read_only | worktree | custom
    allowed_tools: list[str] = field(default_factory=list)
    prompt: str = ""
    provider: str = ""                  # Optional saved provider override
    model: str = ""                     # Optional model ID override

    # Delivery
    delivery: str = "lead"              # lead | memory | both | log_only

    # Runtime bookkeeping
    last_run_at: float | None = None
    next_run_at: float | None = None
    last_status: str = ""
    last_git_sha: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Routine:
        allowed = data.get("allowed_tools")
        return cls(
            id=str(data.get("id") or new_routine_id()),
            name=str(data.get("name") or ""),
            description=str(data.get("description") or ""),
            project_id=str(data.get("project_id") or ""),
            enabled=bool(data.get("enabled", True)),
            trigger_kind=str(data.get("trigger_kind") or "cron"),
            cron_expr=str(data.get("cron_expr") or "0 9 * * *"),
            run_at=float(data["run_at"]) if data.get("run_at") is not None else None,
            poll_interval_minutes=max(1, int(data.get("poll_interval_minutes") or 15)),
            git_branch=str(data.get("git_branch") or ""),
            git_remote=bool(data.get("git_remote", False)),
            command=str(data.get("command") or ""),
            command_timeout_s=max(5, min(3600, int(data.get("command_timeout_s") or 120))),
            agent_mode=str(data.get("agent_mode") or "read_only"),
            allowed_tools=[str(t) for t in allowed] if isinstance(allowed, list) else [],
            prompt=str(data.get("prompt") or ""),
            provider=str(data.get("provider") or ""),
            model=str(data.get("model") or ""),
            delivery=str(data.get("delivery") or "lead"),
            last_run_at=float(data["last_run_at"]) if data.get("last_run_at") is not None else None,
            next_run_at=float(data["next_run_at"]) if data.get("next_run_at") is not None else None,
            last_status=str(data.get("last_status") or ""),
            last_git_sha=str(data.get("last_git_sha") or ""),
            created_at=float(data.get("created_at") or time.time()),
            updated_at=float(data.get("updated_at") or time.time()),
        )


@dataclass
class RoutineRun:
    id: str
    routine_id: str
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    status: str = "running"             # running | ok | error | skipped
    trigger_reason: str = "scheduled"   # scheduled | manual | git_poll
    command_output: str = ""
    command_exit_code: int | None = None
    summary: str = ""
    output: str = ""
    session_id: str = ""
    delivered_to: list[str] = field(default_factory=list)
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RoutineRun:
        delivered = data.get("delivered_to")
        return cls(
            id=str(data.get("id") or new_run_id()),
            routine_id=str(data.get("routine_id") or ""),
            started_at=float(data.get("started_at") or time.time()),
            finished_at=float(data["finished_at"]) if data.get("finished_at") is not None else None,
            status=str(data.get("status") or "running"),
            trigger_reason=str(data.get("trigger_reason") or "scheduled"),
            command_output=str(data.get("command_output") or ""),
            command_exit_code=int(data["command_exit_code"]) if data.get("command_exit_code") is not None else None,
            summary=str(data.get("summary") or ""),
            output=str(data.get("output") or ""),
            session_id=str(data.get("session_id") or ""),
            delivered_to=[str(x) for x in delivered] if isinstance(delivered, list) else [],
            error=str(data.get("error") or ""),
        )
