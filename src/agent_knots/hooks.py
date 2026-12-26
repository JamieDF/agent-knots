"""Session hooks: metrics, the tool-output cap, and auto progress logging.

Registered on every agent session to:
1. Record each model call's tokens and time, and each tool call's time and
   output size (metrics.py). Cost comes from the model's price, if set.
2. Cut tool results past Settings → Runs → tool output (tool_output.py).
3. Auto-log task progress when the agent uses tools.
"""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

from strands.hooks.events import (
    AfterModelCallEvent,
    AfterToolCallEvent,
    BeforeModelCallEvent,
    BeforeToolCallEvent,
)

from agent_knots.events import Event, EventType

if TYPE_CHECKING:
    from agent_knots.session.manager import Session


def register_session_hooks(agent, session: Session) -> None:
    """Register hooks on an agent for a session.

    Args:
        agent: The Strands Agent instance.
        session: The agent-jam Session being observed.
    """
    # ── model calls: tokens, time, cost ────────────────────────────────
    from agent_knots import metrics, runs

    started: dict[str, float] = {}
    reported_usage: dict[tuple[str | None, str | None], tuple[int, int, int, int]] = {}

    def before_model_call(event: BeforeModelCallEvent) -> None:
        started["model"] = time.monotonic()

    def on_model_call(event: AfterModelCallEvent) -> None:
        """Count each model call's tokens and time, per session and role."""
        ms = int((time.monotonic() - started.pop("model", time.monotonic())) * 1000)
        usage: dict = {}
        if event.stop_response:
            # Usage is nested in message.metadata.usage on ModelStopResponse.
            msg = getattr(event.stop_response, "message", None)
            if msg and isinstance(msg, dict):
                usage = (msg.get("metadata") or {}).get("usage") or {}
        tokens_in = int(usage.get("inputTokens", 0) or 0)
        tokens_out = int(usage.get("outputTokens", 0) or 0)
        cached = int(usage.get("cacheReadInputTokens", 0) or 0)
        total = int(usage.get("totalTokens", tokens_in + tokens_out) or 0)
        model = session.model
        if event.invocation_context is not None:
            for row in event.invocation_context.usage_by_model:
                key = (row.provider_name, row.model_id)
                current = (
                    int(row.usage.get("inputTokens", 0) or 0),
                    int(row.usage.get("outputTokens", 0) or 0),
                    int(row.usage.get("totalTokens", 0) or 0),
                    int(row.usage.get("cacheReadInputTokens", 0) or 0),
                )
                previous = reported_usage.get(key, (0, 0, 0, 0))
                reported_usage[key] = current
                delta = tuple(value - previous[index] for index, value in enumerate(current))
                if any(delta) and delta == (tokens_in, tokens_out, total, cached):
                    model = row.model_id or session.model
        cost = runs.cost_usd(model, tokens_in, tokens_out, cached)
        session.tokens_used += tokens_in + tokens_out
        session.cost_usd += cost
        metrics.record_model_call(metrics.ModelCall(
            session_id=session.id, task_id=session.task_id or "",
            role=metrics.role_label(session), model=model,
            input_tokens=tokens_in, output_tokens=tokens_out, cached_tokens=cached,
            ms=ms, ok=event.exception is None, cost_usd=cost,
        ))

    agent.add_hook(before_model_call, BeforeModelCallEvent)
    agent.add_hook(on_model_call, AfterModelCallEvent)

    # ── tool calls: time, output size, and the output cap ─────────────
    def before_tool_call(event: BeforeToolCallEvent) -> None:
        tid = (event.tool_use or {}).get("toolUseId", "") if isinstance(event.tool_use, dict) else ""
        started[f"tool:{tid}"] = time.monotonic()

    def cap_tool_output(event: AfterToolCallEvent) -> None:
        """Cut a long tool result to its start and end (tool_output.py),
        and record the call. Results already cut by their tool (the shell
        cuts stdout and stderr itself) fit and pass through."""
        from agent_knots import tool_output

        tool_use = event.tool_use if isinstance(event.tool_use, dict) else {}
        name = tool_use.get("name") or (
            event.selected_tool.tool_name if event.selected_tool else "unknown")
        t0 = started.pop(f"tool:{tool_use.get('toolUseId', '')}", None)
        ms = int((time.monotonic() - t0) * 1000) if t0 is not None else 0
        result = event.result if isinstance(event.result, dict) else {}
        size = _result_chars(result)
        cut = "full_output_ref" in str(result.get("content", ""))[:200_000]
        limit = runs.load().tool_output_chars
        # A result its tool already cut (the shell's, with full_output_ref)
        # is never cut again: a second cut would save the already-cut text
        # under a second ref, whose line numbers don't match the real
        # output (PR 26 review). Otherwise JSON quoting adds a little, so
        # only results clearly over the cap are cut here.
        if limit and not cut and size > limit * 1.25 and name != "read_output":
            capped, ref = tool_output.cap_result(result, limit, session.id, name)
            if ref:
                event.result = capped
                cut = True
        metrics.record_tool_call(metrics.ToolCall(
            session_id=session.id, role=metrics.role_label(session), tool=name, ms=ms,
            output_chars=size, cut=cut, ok=result.get("status", "success") == "success",
        ))

    agent.add_hook(before_tool_call, BeforeToolCallEvent)
    agent.add_hook(cap_tool_output, AfterToolCallEvent)

    # ── auto progress logging ──────────────────────────────────────────
    def on_tool_call(event: AfterToolCallEvent) -> None:
        """Auto-log task progress when the agent uses tools."""
        task_id = session.task_id
        if not task_id or not event.tool_use:
            return

        tool_name = (event.selected_tool.__name__
                     if event.selected_tool else "unknown")

        # Only log meaningful tools, not internal ones.
        if tool_name in ("log_progress", "read_task", "list_tasks"):
            return

        args = event.tool_use.input if hasattr(event.tool_use, "input") else {}
        args_str = str(args)[:80] if args else ""

        try:
            from agent_knots.storage import task_store
            from agent_knots.task.models import ProgressEntry

            store = task_store()
            task = store.get(task_id)
            if task and not task.status.is_terminal():
                entry_text = f"[{tool_name}] {args_str}".strip()
                entry = ProgressEntry(
                    entry=entry_text,
                    status=task.status,
                    caller=f"agent:{session.id}",
                )
                store.log_progress(task_id, entry)
                session._broadcast(Event(
                    type=EventType.AUTO_LOG,
                    session_id=session.id,
                    message=entry_text,
                ))
        except Exception:
            pass  # Don't break the agent for logging failures.

    agent.add_hook(on_tool_call, AfterToolCallEvent)


def _result_chars(result: dict) -> int:
    """How many characters a ToolResult puts into the context."""
    n = 0
    for block in result.get("content") or []:
        if not isinstance(block, dict):
            continue
        if isinstance(block.get("text"), str):
            n += len(block["text"])
        elif "json" in block:
            try:
                n += len(json.dumps(block["json"], ensure_ascii=False))
            except (TypeError, ValueError):
                pass
    return n
