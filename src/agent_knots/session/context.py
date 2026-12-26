"""What a session sends its model: which tool definitions, and how its
conversation is kept within the model's context.

Both follow the HarnessTax study (see runs.py):

- Tool definitions go out with every call, so a tool a session can't or
  won't use still costs on every turn (up to 31% of the bill in the
  study). trim_tools() sends a session only the tools it may call.
- Compacting early cost more and lost success. LateCompaction keeps the
  whole conversation until the next call would fill compact_at_percent of
  the model's context, then summarises the older part. The first message
  (the brief or the user's request) and the newest messages are kept
  word for word, and tool results are shortened before they're
  summarised, since their full text is saved (tool_output.py).

Before this, sessions used Strands' default, a sliding window of 40
messages: after about 20 tool calls, the earliest turns (the brief, the
first file reads) were silently dropped, with no summary.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from strands.agent.conversation_manager import SummarizingConversationManager
from strands.agent.conversation_manager.compression.context_compression import generate_summary

if TYPE_CHECKING:
    from strands.types.content import Message

# Local servers word a context overflow their own way, and Strands doesn't
# know llama.cpp's. Added so an overflow there is compacted and retried
# rather than ending the run. The list is private to Strands:
# test_llama_cpp_overflow_is_recognised fails if an upgrade moves it.
_LOCAL_OVERFLOW_PATTERNS = ("exceeds the available context size",)


def _teach_overflow_patterns() -> None:
    try:
        from strands.models import _openai_errors

        known = _openai_errors._CONTEXT_WINDOW_OVERFLOW_PATTERNS
        _openai_errors._CONTEXT_WINDOW_OVERFLOW_PATTERNS = (
            *known, *(p for p in _LOCAL_OVERFLOW_PATTERNS if p not in known),
        )
    except Exception:
        pass


_teach_overflow_patterns()

# A worker (a session another agent started) never starts tasks of its
# own or looks through the task list: its lead does. The rest of the task
# tools stay, since a worker reports through them.
WORKER_DROPPED = frozenset({"create_task", "list_tasks", "calculator"})

# Kept whatever the allowlist says: reading back a cut tool output.
ALWAYS_KEPT = frozenset({"read_output"})


def tool_name(t: Any) -> str:
    return str(getattr(t, "tool_name", "") or getattr(t, "__name__", "") or "")


def trim_tools(tools: list[Any], *, allowed: set[str] | frozenset[str] | None, is_child: bool) -> list[Any]:
    """The tools a session is actually sent.

    With an allowlist (a lead, a reviewer), only tools it may call: the
    allowlist, the ones always allowed under one (intervention.py) and
    ALWAYS_KEPT. A tool it can't call would only be refused, so its
    definition is pure cost. A worker loses WORKER_DROPPED. Everyone else
    keeps everything."""
    from agent_knots.intervention import ALWAYS_ALLOWED_WITH_ALLOWLIST

    if allowed is not None:
        keep = set(allowed) | ALWAYS_ALLOWED_WITH_ALLOWLIST | ALWAYS_KEPT
        return [t for t in tools if tool_name(t) in keep]
    if is_child:
        return [t for t in tools if tool_name(t) not in WORKER_DROPPED]
    return tools


SUMMARY_PROMPT = """You are compacting the working memory of a coding agent so it can keep \
going with less context. The agent will see your summary in place of the older part of its \
conversation, followed by its most recent messages word for word. Write the summary for that \
agent, in the third person, as compact bullet points under these headings:

## Task
What it was asked to do, with every rule, constraint and acceptance criterion it was given, \
word for word where they are specific.

## Done so far
What it changed (file paths and what changed), commands it ran and what they showed \
(pass/fail counts, the key error lines), decisions it made and why.

## Facts learned
Specific findings it will need again: paths, function and class names, line numbers, config \
values, versions, how the tests are run, what didn't work. Keep any read_output ref that \
points at an output it may need again.

## Open
What is still left to do, and anything it was waiting on or unsure about.

Be specific and leave nothing out that the agent would otherwise have to rediscover by \
reading files or running commands again. Do not add advice or commentary. Do not call tools."""

# Tool results are cut to this many characters before summarising: the
# summary needs what a result showed, not all of it, and the full text
# is saved (tool_output.py).
SUMMARY_TOOL_RESULT_CHARS = 1500
SUMMARY_RETRY_DELAYS_S = (0.5, 1.0)


def _shorten_tool_results(messages: list[Message]) -> list[Message]:
    from agent_knots.tool_output import head_tail

    out: list[Message] = []
    for m in messages:
        content = []
        for block in m.get("content", []):
            tr = block.get("toolResult") if isinstance(block, dict) else None
            if tr:
                parts = []
                for c in tr.get("content", []) or []:
                    text = c.get("text") if isinstance(c, dict) else None
                    if text is None and isinstance(c, dict) and "json" in c:
                        text = str(c["json"])
                    if text is None:
                        continue
                    if len(text) > SUMMARY_TOOL_RESULT_CHARS:
                        head, tail, cut = head_tail(text, SUMMARY_TOOL_RESULT_CHARS)
                        text = f"{head}\n[... {cut:,} characters cut ...]\n{tail}"
                    parts.append({"text": text})
                block = {"toolResult": {**tr, "content": parts or [{"text": ""}]}}
            content.append(block)
        out.append({**m, "content": content})
    return out


def _chars(messages: list[Message]) -> int:
    import json

    try:
        return len(json.dumps(messages, default=str))
    except (TypeError, ValueError):
        return 0


def _message_text(m: Message) -> str:
    return "\n".join(
        b["text"] for b in m.get("content", []) if isinstance(b, dict) and isinstance(b.get("text"), str)
    )


class LateCompaction(SummarizingConversationManager):
    """Summarise the older conversation once it fills compact_at_percent of
    the model's context (proactive), or when the model says it overflowed
    (reactive, always on)."""

    def __init__(self, session: Any, *, at_percent: int | None, keep_recent: int,
                 summary_model: Any = None) -> None:
        super().__init__(
            # Summarise everything but the newest keep_recent messages.
            summary_ratio=0.8,
            preserve_recent_messages=keep_recent,
            summarization_system_prompt=SUMMARY_PROMPT,
            pin_first=1,
            proactive_compression=(
                {"compression_threshold": at_percent / 100} if at_percent else None
            ),
        )
        self._session = session
        self._summary_model = summary_model
        self.compactions = 0
        # After a compaction, no proactive one until the conversation is
        # back above this many tokens (see _on_before_model_call_threshold).
        self._floor = 0
        self._warned_small = False

    def _on_before_model_call_threshold(self, event: Any) -> None:
        """Strands' threshold check, plus a guard against compacting on
        every call. Without it, a context that the fixed prompt, the tool
        definitions and the newest messages nearly fill on their own is
        compacted again before each call, each time summarising only the
        two or three messages that arrived since (seen on a real run).
        So after compacting, wait until the conversation has grown by a
        tenth of the context before compacting again."""
        projected = event.projected_input_tokens
        if self._compression_threshold is None or projected is None:
            return
        if projected < self._floor:
            return
        limit = event.agent.model.context_window_limit or 200_000
        before = _chars(event.agent.messages)
        super()._on_before_model_call_threshold(event)
        after = _chars(event.agent.messages)
        if after >= before:
            if projected >= self._compression_threshold * limit:
                # It tried and there was nothing to summarise yet (only the
                # pinned brief and the kept messages): don't retry every call.
                self._floor = projected + limit // 10
            return
        after_tokens = max(0, projected - (before - after) // 4)
        self._floor = after_tokens + limit // 10
        still_full = after_tokens >= (self._compression_threshold - 0.1) * limit
        if still_full:
            # Compacting can't get well under the threshold: from here on,
            # only compact close to the limit.
            self._floor = max(self._floor, int(limit * 0.92))
        if still_full and not self._warned_small:
            self._warned_small = True
            self._notice(
                f"Still {round(100 * after_tokens / limit)}% full after compacting: the prompt, "
                f"tool definitions and newest messages take most of this model's "
                f"{limit:,}-token context. A bigger context size (Settings → Models) or "
                f"fewer kept messages (Settings → Runs) would help."
            )

    def _notice(self, text: str) -> None:
        from agent_knots.events import Event, EventType

        s = self._session
        if s is None:
            return
        try:
            s._broadcast(Event(type=EventType.COMPACTED, session_id=s.id, message=text,
                               data={"kind": "notice"}))
        except Exception:
            pass

    def _generate_summary_with_model(
        self, messages: list[Message], agent: Any, invocation_context: Any = None,
    ) -> Message:
        from strands._async import run_async

        model = self._summary_model or agent.model
        trimmed = _shorten_tool_results(messages)
        # A conversation that starts with an assistant turn or a tool
        # result isn't a valid request: give it a user turn to start from.
        if trimmed and (trimmed[0].get("role") != "user" or any(
                "toolResult" in b for b in trimmed[0].get("content", []))):
            trimmed = [{"role": "user", "content": [{"text": "(earlier conversation)"}]}, *trimmed]
        from agent_knots.retry import is_transient_model_error

        async def generate() -> Message:
            attempt = 0
            while True:
                try:
                    return await generate_summary(
                        trimmed, model, self.summarization_system_prompt, invocation_context,
                    )
                except Exception as exc:
                    if (
                        attempt >= len(SUMMARY_RETRY_DELAYS_S)
                        or not is_transient_model_error(exc)
                    ):
                        raise
                    await asyncio.sleep(SUMMARY_RETRY_DELAYS_S[attempt])
                    attempt += 1

        return run_async(generate)

    def reduce_context(self, agent: Any, e: Exception | None = None, **kwargs: Any) -> None:
        before = len(agent.messages)
        previous_summary = self._summary_message
        previous_budget = self._truncation_budget
        t0 = time.monotonic()
        super().reduce_context(agent, e, **kwargs)
        after = len(agent.messages)
        if self._summary_message is not previous_summary:
            self.compactions += 1
            ms = int((time.monotonic() - t0) * 1000)
            summary = _message_text(self._summary_message) if self._summary_message else ""
            summary_tag = {"custom": {"compaction_summary": True}}
            if self._summary_message is not None:
                self._summary_message.setdefault("metadata", {}).update(summary_tag)
            self._report(before, after, ms, summary, reactive=e is not None)
            return
        if previous_budget == 1 and self._truncation_budget > previous_budget:
            self._notice(
                "Too long for this model's context, so the longest messages were "
                "shortened. The agent now sees only their start and end."
            )

    def _report(self, before: int, after: int, ms: int, summary: str, *, reactive: bool) -> None:
        from agent_knots import metrics
        from agent_knots.events import Event, EventType

        s = self._session
        if s is None:
            return
        metrics.record_model_call(metrics.ModelCall(
            session_id=s.id, task_id=s.task_id or "", role=metrics.role_label(s),
            model=s.model, kind="compaction", ms=ms,
            # The summary's own size; the input isn't reported by
            # generate_summary, so it's counted as the model call's ms only.
            output_tokens=len(summary) // 4,
        ))
        try:
            s._broadcast(Event(
                type=EventType.COMPACTED,
                session_id=s.id,
                message=(
                    f"Summarised {before - after + 1} older messages to stay within the "
                    f"model's context{' (it overflowed)' if reactive else ''}"
                ),
                data={"before": before, "after": after, "ms": ms, "summary": summary[:20000],
                      "reactive": reactive},
            ))
        except Exception:
            pass


def _make_summary_model(settings: Any) -> Any:
    if not settings.compaction_provider:
        return None
    from agent_knots.provider import resolve_provider_profile

    cfg = resolve_provider_profile(settings.compaction_provider)
    if cfg is None or not cfg.api_key:
        return None
    from agent_knots.session.manager import SessionManager

    return SessionManager._build_model_instance(cfg)


def make_conversation_manager(
    session: Any,
    provider: Any,
    *,
    archive_dir: str | Path | None = None,
    settings: Any = None,
) -> Any:
    """The configured conversation manager, with experimental offload opt-in."""
    from agent_knots import runs

    rs = settings or runs.load()
    summary_model = _make_summary_model(rs)
    if rs.context_offload:
        if archive_dir is None:
            raise ValueError("Context offload needs a session archive directory")
        from agent_knots.session.context_spike import build_context_manager

        tool_result_tokens = (
            max(1, rs.tool_output_chars // 4) if rs.tool_output_chars else 1500
        )
        return build_context_manager(
            archive_dir,
            summary_model=summary_model,
            tool_result_tokens=tool_result_tokens,
            compact_at_percent=rs.compact_at_percent if rs.compaction else None,
            keep_recent=rs.keep_recent_messages,
        )
    return LateCompaction(
        session,
        at_percent=rs.compact_at_percent if rs.compaction else None,
        keep_recent=rs.keep_recent_messages,
        summary_model=summary_model,
    )
