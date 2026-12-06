"""Event types shared across the cockpit, session manager, and Strands bridge.

These are the structured events that flow through the system. Strands hook
events are translated into these types for consumption by TUI and web UIs.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any


class EventType(StrEnum):
    MESSAGE = "message"
    THINKING = "thinking"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    # No backend code broadcasts this yet — the frontend (AgentThread's
    # EventRow "blocker"/"ask" branch) and the TUI (app.py) both already
    # have real, working rendering for it, waiting on a producer that was
    # never built. Not dead code — a half-built feature.
    BLOCKER = "blocker"
    STATE_CHANGE = "state_change"
    ERROR = "error"
    # Atelier event kinds — see events.py's serialize_event() for the wire
    # format these are sent in over SSE.
    AUTO_LOG = "auto_log"
    STEER = "steer"
    DELEGATE = "delegate"
    CHECKPOINT = "checkpoint"
    USER = "user"
    ENDED = "ended"
    # Memory activity in a transcript: hints given with a message, or a
    # memory the agent saved (data.kind "hints" / "saved").
    MEMORY = "memory"
    # The conversation was compacted (session/context.py): data has the
    # message counts before and after, and the summary.
    COMPACTED = "compacted"


@dataclass
class ToolCall:
    """Describes a tool invocation by the agent."""

    id: str
    name: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolResult:
    """Outcome of a tool invocation."""

    tool_call_id: str
    stdout: str = ""
    stderr: str = ""
    exit_code: int = 0
    error: str = ""


@dataclass
class Event:
    """A structured event from an agent session."""

    type: EventType
    session_id: str
    timestamp: float = field(default_factory=time.time)
    message: str = ""
    tool_call: ToolCall | None = None
    tool_result: ToolResult | None = None
    error: str = ""
    data: dict[str, Any] | None = None


def serialize_event(event: Event) -> dict[str, Any]:
    """Serialize an Event to a JSON-safe dict for the SSE wire format.

    Replaces the old format_event_html() approach — the frontend now
    owns all rendering, so this just needs to be a faithful JSON mirror
    of the dataclass (with `type` as its string value).
    """
    d = asdict(event)
    d["type"] = event.type.value
    return d


def event_from_dict(d: dict[str, Any]) -> Event:
    """Inverse of serialize_event, for replaying a stored transcript into a
    resumed session. Unknown event types fall back to MESSAGE."""
    try:
        etype = EventType(d.get("type", "message"))
    except ValueError:
        etype = EventType.MESSAGE
    tc = d.get("tool_call")
    tr = d.get("tool_result")
    return Event(
        type=etype,
        session_id=d.get("session_id", ""),
        timestamp=float(d.get("timestamp") or time.time()),
        message=d.get("message") or "",
        tool_call=ToolCall(id=tc.get("id", ""), name=tc.get("name", ""), args=tc.get("args") or {})
        if isinstance(tc, dict) else None,
        tool_result=ToolResult(
            tool_call_id=tr.get("tool_call_id", ""), stdout=tr.get("stdout", ""),
            stderr=tr.get("stderr", ""), exit_code=tr.get("exit_code", 0),
            error=tr.get("error", ""),
        ) if isinstance(tr, dict) else None,
        error=d.get("error") or "",
        data=d.get("data"),
    )
