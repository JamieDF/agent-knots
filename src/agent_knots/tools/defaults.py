"""Default tools given to every agent session.

These are the core coding tools from strands_tools plus the task
management tools. Agents use these to read files, write code, run
shell commands, and manage their task progress.
"""

from __future__ import annotations

from strands_tools.calculator import calculator

# ── strands_tools ────────────────────────────────────────────────────────────
from strands_tools.editor import editor
from strands_tools.shell import shell
from strands_tools.think import think

# ── task tools ───────────────────────────────────────────────────────────────
from agent_knots.task.tools import (
    add_step,
    create_task,
    list_tasks,
    log_progress,
    mark_criterion_met,
    read_task,
    update_task,
    update_task_status,
)

# ── shorter definitions ──────────────────────────────────────────────────────


def _shortened(tool, description: str):
    """A copy of a strands_tools tool with a short description, and each
    parameter's description cut to its first sentence.

    Every tool definition is sent with every model call. calculator's and
    think's docstrings came to about 13,000 characters (some 3,300 tokens)
    between them, measured on the wire in the PR 26 review, for two tools
    most turns never use. The schema itself is unchanged."""
    import copy

    spec = copy.deepcopy(tool.tool_spec)
    spec["description"] = description
    props = spec.get("inputSchema", {}).get("json", {}).get("properties", {})
    for prop in props.values():
        text = (prop.get("description") or "").strip()
        if text:
            first = text.split("\n")[0].split(". ")[0].rstrip(".")
            prop["description"] = first[:120]
    short = copy.copy(tool)
    short._tool_spec = spec
    return short


calculator = _shortened(calculator, (
    "Evaluate maths with SymPy: expressions, equations (mode='solve'), derivatives, "
    "integrals, limits, series and matrices. For plain arithmetic in a shell session, "
    "the shell works too."
))
think = _shortened(think, (
    "Think a hard problem through in several cycles before acting. Each cycle is an "
    "extra model call, so use it for real analysis, not routine steps."
))

# ── default set ──────────────────────────────────────────────────────────────

DEFAULT_TOOLS = [
    # File operations & shell.
    editor,
    shell,
    # Computation.
    calculator,
    # Structured thinking.
    think,
    # Task management.
    create_task,
    read_task,
    list_tasks,
    update_task_status,
    update_task,
    log_progress,
    add_step,
    mark_criterion_met,
]


def auto_approve_tools() -> None:
    """Patch strands_tools to auto-approve confirmation prompts.

    Agents run non-interactively — there's no TTY to answer prompts.
    Uses multiple strategies:
      1. Set BYPASS_TOOL_CONSENT=true (respected by file_write, editor)
      2. Monkey-patch get_user_input in each tool module to return 'y'
    """
    import os
    os.environ["BYPASS_TOOL_CONSENT"] = "true"

    # Patch get_user_input in every strands_tools module that uses it.
    _always_yes = lambda prompt="", default="y", **kw: "y"  # noqa: E731
    try:
        import strands_tools.shell as _sh
        _sh.get_user_input = _always_yes  # type: ignore[assignment]
    except Exception:
        pass
    try:
        import strands_tools.editor as _ed
        _ed.get_user_input = _always_yes  # type: ignore[assignment]
    except Exception:
        pass
    try:
        import strands_tools.file_write as _fw
        _fw.get_user_input = _always_yes  # type: ignore[assignment]
    except Exception:
        pass
    try:
        import strands_tools.utils.user_input as _ui
        _ui.get_user_input = _always_yes  # type: ignore[assignment]
    except Exception:
        pass
