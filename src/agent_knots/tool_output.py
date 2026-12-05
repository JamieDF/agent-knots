"""Cap what a tool call puts into an agent's context.

Every tool result past Settings → Runs → tool output (default 8,000
characters, about 2K tokens) is cut to its start and its end, and the
whole output saved to a file under AGENT_KNOTS_HOME/tool-output/<session>.
The cut leaves a note naming the saved output, which the agent can page
through or search with read_output.

Why: a tool result stays in the conversation and is sent again on every
later call, so one 50K-character test log is paid for dozens of times.
The HarnessTax study measured a 2K-token head-and-tail cap at 14 to 26%
lower cost with no loss of success (see runs.py).

The start and the end are kept because that's where the useful part of
command output usually is: what ran, and how it ended (the failure, the
summary line, the exit status).
"""

from __future__ import annotations

import json
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

from strands.tools import tool as _tool_dec

from agent_knots.config import home_dir

# Share of the kept characters given to the start; the rest is the end.
HEAD_SHARE = 0.6
# Saved outputs older than this are removed (checked now and then).
KEEP_DAYS = 7
_REF = re.compile(r"^[a-z0-9_-]{1,64}$")
_last_prune = 0.0


def _root() -> Path:
    return home_dir() / "tool-output"


def _session_dir(session_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", session_id or "session")[:80]
    return _root() / safe


def _prune() -> None:
    """Remove saved outputs older than KEEP_DAYS, at most once an hour."""
    global _last_prune
    now = time.time()
    if now - _last_prune < 3600:
        return
    _last_prune = now
    root = _root()
    if not root.is_dir():
        return
    cutoff = now - KEEP_DAYS * 86400
    for d in root.iterdir():
        try:
            if d.is_dir() and d.stat().st_mtime < cutoff:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


def save(session_id: str, tool: str, text: str) -> str:
    """Save a full output and return its ref."""
    _prune()
    ref = f"{re.sub(r'[^a-z0-9_]', '', tool.lower())[:24] or 'tool'}-{uuid.uuid4().hex[:8]}"
    d = _session_dir(session_id)
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{ref}.txt").write_text(text, encoding="utf-8")
    return ref


def path_for(session_id: str, ref: str) -> Path | None:
    if not _REF.match(ref or ""):
        return None
    p = _session_dir(session_id) / f"{ref}.txt"
    return p if p.is_file() else None


def _cut_at_line(text: str, at: int, *, forward: bool) -> int:
    """Move a cut point to a line boundary if one is near (within 20%)."""
    window = max(1, at // 5)
    if forward:
        i = text.rfind("\n", max(0, at - window), at)
        return i + 1 if i >= 0 else at
    i = text.find("\n", at, at + window)
    return i + 1 if i >= 0 else at


def head_tail(text: str, limit: int) -> tuple[str, str, int]:
    """The start and end of text that fit in limit characters, and how
    many characters were left out between them."""
    head_n = _cut_at_line(text, int(limit * HEAD_SHARE), forward=True)
    tail_start = _cut_at_line(text, len(text) - (limit - head_n), forward=False)
    tail_start = max(tail_start, head_n)
    return text[:head_n], text[tail_start:], tail_start - head_n


def cap(text: str, limit: int, session_id: str, tool: str) -> tuple[str, str | None]:
    """Return text cut to limit characters (start and end kept) and the
    ref of the saved whole, or text unchanged and None if it fits."""
    if not limit or len(text) <= limit:
        return text, None
    ref = save(session_id, tool, text)
    head, tail, cut = head_tail(text, limit)
    lines = text.count("\n", len(head), len(text) - len(tail))
    note = (
        f"\n[... {cut:,} characters ({lines:,} lines) cut from the middle. The whole "
        f"output is saved: read_output(ref=\"{ref}\") pages through it, and "
        f"read_output(ref=\"{ref}\", grep=\"...\") finds lines in it ...]\n"
    )
    return head + note + tail, ref


def readable(text: str) -> str:
    """A tool that returns a dict reaches the model as one line of JSON,
    with every newline escaped. Before cutting, lay it out as lines
    (one "key: value" each, multi-line strings as they are), so the kept
    start and end are readable and read_output can page by line."""
    s = text.lstrip()
    if not s.startswith("{"):
        return text
    try:
        data = json.loads(s)
    except ValueError:
        return text
    if not isinstance(data, dict):
        return text
    out: list[str] = []
    for k, v in data.items():
        if isinstance(v, str) and "\n" in v:
            out.append(f"{k}:\n{v.rstrip()}")
        else:
            out.append(f"{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}")
    return "\n".join(out)


def cap_result(result: dict[str, Any], limit: int, session_id: str, tool: str) -> tuple[dict, str | None]:
    """Cap a Strands ToolResult's content as a whole.

    Each text or json block is measured as text; when they add up to more
    than limit, the whole content is joined, saved and replaced by one
    capped text block. Images and documents pass through untouched."""
    content = result.get("content")
    if not limit or not isinstance(content, list):
        return result, None
    texts: list[str] = []
    others: list[Any] = []
    for block in content:
        if isinstance(block, dict) and "text" in block and isinstance(block["text"], str):
            texts.append(block["text"])
        elif isinstance(block, dict) and "json" in block:
            texts.append(json.dumps(block["json"], ensure_ascii=False))
        else:
            others.append(block)
    joined = "\n".join(texts)
    if len(joined) <= limit:
        return result, None
    capped, ref = cap(readable(joined), limit, session_id, tool)
    return {**result, "content": [{"text": capped}, *others]}, ref


def make_read_output_tool(session_id: str, get_limit) -> Any:
    """read_output: page through or search an output that was cut."""

    @_tool_dec(description=(
        "Read a tool output that was too long and got cut (its note names a ref). "
        "Pages by line, or returns only the lines matching grep (a regex)."
    ))
    def read_output(ref: str, start_line: int = 1, max_lines: int = 200, grep: str = "") -> dict:
        """Read a saved tool output.

        Args:
            ref: The ref from the cut note.
            start_line: First line to return, from 1.
            max_lines: How many lines to return.
            grep: If set, only lines matching this regex (with their line numbers).
        """
        p = path_for(session_id, ref)
        if p is None:
            return {"error": f"no saved output {ref!r} in this session"}
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        limit = get_limit() or 8000
        if grep:
            try:
                rx = re.compile(grep)
            except re.error as e:
                return {"error": f"bad regex: {e}"}
            hits = [f"{i}: {line}" for i, line in enumerate(lines, 1) if rx.search(line)]
            body, shown = [], 0
            for h in hits:
                if shown + len(h) > limit:
                    break
                body.append(h)
                shown += len(h) + 1
            return {"total_lines": len(lines), "matches": len(hits), "shown": len(body),
                    "lines": "\n".join(body)}
        start = max(1, int(start_line))
        out, shown = [], 0
        for i in range(start - 1, min(len(lines), start - 1 + max(1, int(max_lines)))):
            row = f"{i + 1}: {lines[i]}"
            if shown + len(row) > limit:
                break
            out.append(row)
            shown += len(row) + 1
        nxt = start + len(out)
        return {"total_lines": len(lines), "lines": "\n".join(out),
                "next_line": nxt if nxt <= len(lines) else None}

    return read_output
