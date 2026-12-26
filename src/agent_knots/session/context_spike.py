"""Opt-in Strands context offload spike. LateCompaction remains the default."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from strands.context_manager import ContextManager, Offload
from strands.storage import LocalFileStorage

from agent_knots.session.context import SUMMARY_PROMPT


def archive_dir_for(session_id: str) -> Path:
    """The durable archive shared by a session's original and resumed agents."""
    from agent_knots.config import home_dir

    safe = re.sub(r"[^A-Za-z0-9_-]", "_", session_id or "session")[:80]
    return home_dir() / "context-offload" / safe


def build_context_manager(
    archive_dir: str | Path,
    *,
    summary_model: Any = None,
    tool_result_tokens: int = 1500,
    compact_at_percent: int | None = 85,
    keep_recent: int = 12,
) -> ContextManager:
    """Build the comparison manager with durable, retrievable offload archives.

    The empty namespace marks the already session-scoped directory as
    caller-scoped, preventing a fresh SDK session namespace on resume.
    """
    summarize_config = {
        "system_prompt": SUMMARY_PROMPT,
        **({"model": summary_model} if summary_model is not None else {}),
    }
    strategies = [
        Offload.truncate(
            "tool_results", {"preview_tokens": max(1, tool_result_tokens // 2)}
        ).when(block_threshold=tool_result_tokens),
    ]
    if compact_at_percent is not None:
        strategies.append(Offload.summarize("*", summarize_config).when(
            context_utilization=f"{compact_at_percent}%", preserve_recent=keep_recent
        ))
    return ContextManager(
        strategies=strategies,
        archive={"storage": LocalFileStorage(str(archive_dir)).namespace("")},
    )
