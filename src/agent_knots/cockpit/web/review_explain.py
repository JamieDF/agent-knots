"""Helper-model powered "Explain this" walkthrough and Q&A for the Review screen.

Uses the configured Helper model (`memory.llm.provider_for("")` ->
Settings -> Runs `compaction_provider`, falling back to the primary provider)
to turn a task's spec, agent progress log, and branch diffs into:
  1. A structured step-by-step walkthrough with exact file + line ranges that
     highlight directly inside DiffView, plus "Worth double-checking" callouts.
  2. Grounded follow-up Q&A for specific reviewer questions.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from agent_knots.memory import llm
from agent_knots.memory.models import ModelError
from agent_knots.task.models import Task

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
_HEADER_RE = re.compile(
    r"^(diff --git|index |--- |\+\+\+ |(new|deleted) file mode |old mode |new mode |similarity index |rename (from|to) )"
)

# Bounded in-memory cache keyed by (task_id, content_hash, model) so switching
# tabs or revisiting a review doesn't re-run the Helper model needlessly.
_CACHE: dict[tuple[str, str, str], dict[str, Any]] = {}
_CACHE_MAX = 64

_MAX_DIFF_CHARS = 18_000
_MAX_FILE_DIFF_CHARS = 4_500


def clear_cache() -> None:
    """Clear the walkthrough cache (mainly for tests)."""
    _CACHE.clear()


def _annotate_diff_with_line_numbers(raw_diff: str, max_chars: int = _MAX_FILE_DIFF_CHARS) -> str:
    """Annotate unified diff lines with explicit new-file line numbers (`L42:+...`)
    so the Helper model can cite accurate `start_line` / `end_line` spans."""
    out: list[str] = []
    old_ln = 1
    new_ln = 1
    total = 0

    for line in raw_diff.splitlines():
        if _HEADER_RE.match(line):
            continue
        if line.startswith("@@"):
            m = _HUNK_RE.match(line)
            if m:
                old_ln = int(m.group(1))
                new_ln = int(m.group(2))
            entry = line
        elif line.startswith("\\ "):
            entry = line
        elif line.startswith("+"):
            entry = f"L{new_ln}:+{line[1:]}"
            new_ln += 1
        elif line.startswith("-"):
            entry = f"L{old_ln}(old):-{line[1:]}"
            old_ln += 1
        elif line.startswith(" "):
            entry = f"L{new_ln}: {line[1:]}"
            old_ln += 1
            new_ln += 1
        else:
            entry = f"L{new_ln}: {line}"
            old_ln += 1
            new_ln += 1

        if total + len(entry) + 1 > max_chars:
            out.append("... (truncated)")
            break
        out.append(entry)
        total += len(entry) + 1
    return "\n".join(out)


def _build_context(task: Task, diffs_by_file: dict[str, str]) -> tuple[str, str]:
    """Assemble the compact prompt context and a stable content fingerprint."""
    parts: list[str] = [
        f"Task: {task.title} (id={task.id}, priority={task.priority.value})",
    ]
    if task.description.strip():
        parts.append(f"Description:\n{task.description.strip()}")

    if task.acceptance_criteria:
        crit_lines = []
        for idx, c in enumerate(task.acceptance_criteria, 1):
            mark = "MET" if c in task.criteria_met else "NOT MET"
            crit_lines.append(f"  {idx}. [{mark}] {c}")
        parts.append("Acceptance criteria:\n" + "\n".join(crit_lines))

    if task.progress:
        prog_lines = [
            f"  - ({p.caller or 'agent'}) {p.entry}"
            for p in task.progress[-6:]
            if p.entry
        ]
        if prog_lines:
            parts.append("Agent progress notes:\n" + "\n".join(prog_lines))

    if diffs_by_file:
        diff_sections: list[str] = []
        used = 0
        for fname in sorted(diffs_by_file.keys()):
            raw = diffs_by_file[fname]
            remaining = max(600, _MAX_DIFF_CHARS - used)
            annotated = _annotate_diff_with_line_numbers(raw, max_chars=min(_MAX_FILE_DIFF_CHARS, remaining))
            block = f"=== FILE: {fname} ===\n{annotated}"
            diff_sections.append(block)
            used += len(block)
            if used >= _MAX_DIFF_CHARS:
                break
        parts.append("Changed files (prefixed with L<new_line> numbers):\n\n" + "\n\n".join(diff_sections))
    else:
        parts.append("Changed files: (none — non-git workspace or no diff lines)")

    ctx = "\n\n".join(parts)
    digest = hashlib.sha256(ctx.encode("utf-8", errors="replace")).hexdigest()[:16]
    return ctx, digest


_WALKTHROUGH_SYSTEM = """You are a senior code reviewer helping a human quickly understand why an AI coding agent made these changes.
Read the task specification, acceptance criteria, agent progress notes, and annotated diffs (each added/context line is prefixed with `L<number>:`).

Return ONLY a valid JSON object with this exact schema:
{
  "overview": "2-3 crisp sentences explaining the overall design rationale and why this approach was chosen.",
  "steps": [
    {
      "title": "Short imperative/descriptive title (3-8 words)",
      "file": "exact relative filename from the diff (or empty string if no diffs)",
      "start_line": 10,
      "end_line": 24,
      "explanation": "1-3 sentences explaining WHY these lines changed, the trade-off, and how they support the task."
    }
  ],
  "checks": [
    {
      "title": "Short risk, edge-case, or unmet-criterion title",
      "detail": "1-2 concise sentences on what the human reviewer should verify before approving.",
      "file": "exact relative filename (or empty string)",
      "suggestion": "A concise, ready-to-send change request note if the human decides to send this back."
    }
  ]
}

Rules:
- Produce 2 to 5 walkthrough `steps` ordered logically (most important first). Use exact filenames from `=== FILE: ... ===` and accurate `start_line` / `end_line` matching the `L<number>:` prefixes.
- Produce 1 to 3 genuinely useful `checks` (prioritize any `[NOT MET]` acceptance criteria, subtle edge cases, security/error handling, or backwards-compatibility trade-offs). Do not invent fake bugs.
- Be concise, direct, and grounded strictly in the provided diff and task context."""


_ASK_SYSTEM = """You are a senior code reviewer answering a human reviewer's specific question about an AI agent's changes.
Stay grounded strictly in the task spec, agent progress notes, and annotated diffs provided.

Return ONLY a valid JSON object with this exact schema:
{
  "answer": "Clear, direct answer (2-5 sentences, citing exact filenames/line numbers when helpful).",
  "suggested_change_request": "Optional concise change-request note the human could send back to the agent if their question surfaced an issue, or empty string if no change is needed."
}"""


def _coerce_int(val: Any) -> int | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        n = int(val)
        return n if n > 0 else None
    except (TypeError, ValueError):
        return None


def _normalize_walkthrough(
    raw: dict[str, Any],
    known_files: set[str],
    model: str,
) -> dict[str, Any]:
    overview = str(raw.get("overview") or "").strip()
    steps_in = raw.get("steps")
    steps: list[dict[str, Any]] = []
    if isinstance(steps_in, list):
        for item in steps_in[:8]:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            explanation = str(item.get("explanation") or "").strip()
            if not title and not explanation:
                continue
            fname = str(item.get("file") or "").strip()
            if known_files and fname and fname not in known_files:
                # Try basename match if model dropped a directory prefix.
                match = next((k for k in known_files if k.endswith("/" + fname) or k == fname), "")
                fname = match
            start_line = _coerce_int(item.get("start_line"))
            end_line = _coerce_int(item.get("end_line"))
            if start_line is not None and (end_line is None or end_line < start_line):
                end_line = start_line
            steps.append({
                "title": title or (fname or "Change"),
                "file": fname,
                "start_line": start_line,
                "end_line": end_line,
                "explanation": explanation,
            })

    checks_in = raw.get("checks")
    checks: list[dict[str, Any]] = []
    if isinstance(checks_in, list):
        for item in checks_in[:5]:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            detail = str(item.get("detail") or "").strip()
            if not title and not detail:
                continue
            fname = str(item.get("file") or "").strip()
            if known_files and fname and fname not in known_files:
                fname = next((k for k in known_files if k.endswith("/" + fname) or k == fname), "")
            checks.append({
                "title": title or "Check before approving",
                "detail": detail,
                "file": fname,
                "suggestion": str(item.get("suggestion") or "").strip(),
            })

    return {
        "overview": overview or "Review the changed files below against the task's acceptance criteria.",
        "steps": steps,
        "checks": checks,
        "model": model,
    }


def generate_walkthrough(
    task: Task,
    diffs_by_file: dict[str, str],
    *,
    refresh: bool = False,
) -> dict[str, Any]:
    """Generate (or return cached) guided walkthrough for a task in review."""
    provider = llm.provider_for("")
    if provider is None:
        raise ModelError("No model is configured. Set up a provider or Helper model in Settings.")

    ctx, digest = _build_context(task, diffs_by_file)
    cache_key = (task.id, digest, provider.model)
    if not refresh and cache_key in _CACHE:
        return {**_CACHE[cache_key], "cached": True}

    raw = llm.chat_json(provider, _WALKTHROUGH_SYSTEM, ctx, max_tokens=1600)
    result = _normalize_walkthrough(raw, set(diffs_by_file.keys()), provider.model)

    if len(_CACHE) >= _CACHE_MAX:
        _CACHE.pop(next(iter(_CACHE)))
    _CACHE[cache_key] = result
    return {**result, "cached": False}


def answer_question(
    task: Task,
    diffs_by_file: dict[str, str],
    question: str,
    *,
    active_file: str = "",
    history: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Answer a reviewer's follow-up question about the changes using the Helper model."""
    q = question.strip()
    if not q:
        raise ValueError("Question cannot be empty.")

    provider = llm.provider_for("")
    if provider is None:
        raise ModelError("No model is configured. Set up a provider or Helper model in Settings.")

    ctx, _ = _build_context(task, diffs_by_file)
    prompt_parts = [ctx]
    if active_file:
        prompt_parts.append(f"Reviewer is currently looking at file: {active_file}")
    if history:
        turns = []
        for turn in history[-6:]:
            tq = str(turn.get("q") or "").strip()
            ta = str(turn.get("a") or "").strip()
            if tq:
                turns.append(f"Reviewer: {tq}")
            if ta:
                turns.append(f"Assistant: {ta}")
        if turns:
            prompt_parts.append("Prior Q&A:\n" + "\n".join(turns))
    prompt_parts.append(f"Reviewer question:\n{q}")

    raw = llm.chat_json(provider, _ASK_SYSTEM, "\n\n".join(prompt_parts), max_tokens=900)
    answer = str(raw.get("answer") or "").strip()
    if not answer:
        raise ModelError("The helper model returned an empty answer.")
    return {
        "answer": answer,
        "suggested_change_request": str(raw.get("suggested_change_request") or "").strip(),
        "model": provider.model,
    }
