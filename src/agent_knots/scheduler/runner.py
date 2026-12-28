"""Routine execution engine and background scheduler loop."""

from __future__ import annotations

import asyncio
import logging
import subprocess
import time
from pathlib import Path
from typing import Any

from agent_knots.events import EventType
from agent_knots.scheduler.models import (
    READ_ONLY_TOOLS,
    WRITE_TOOLS,
    Routine,
    RoutineRun,
    new_run_id,
)
from agent_knots.scheduler.store import compute_next_run

logger = logging.getLogger(__name__)

# In-process overlap guard: never run two instances of the same routine at once.
_running_ids: set[str] = set()
_AGENT_TIMEOUT_S = 600.0
_MAX_CMD_OUTPUT = 24_000


def _resolve_workspace_dir(project_id: str) -> str | None:
    if not project_id:
        return None
    from agent_knots.storage import project_store

    proj = project_store().get(project_id)
    if proj and proj.repository and Path(proj.repository).is_dir():
        return proj.repository
    return None


def _check_git_poll(routine: Routine) -> tuple[bool, str, str]:
    """Check whether the watched git ref changed since routine.last_git_sha.

    Returns (changed, current_sha, context_text). On the very first poll
    (no baseline SHA saved yet), returns (False, current_sha, "") so the
    baseline can be stored without firing spuriously on existing history.
    """
    from agent_knots.storage import project_store

    proj = project_store().get(routine.project_id) if routine.project_id else None
    repo = Path(proj.repository) if (proj and proj.repository) else None
    if repo is None or not repo.is_dir():
        raise RuntimeError(f"Workspace {routine.project_id!r} has no readable repository path.")

    branch = routine.git_branch.strip() or (proj.default_branch if proj else "") or "HEAD"

    if routine.git_remote:
        ref = "HEAD" if branch == "HEAD" else f"refs/heads/{branch}"
        proc = subprocess.run(
            ["git", "ls-remote", "origin", ref],
            cwd=repo, capture_output=True, text=True, timeout=30,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"git ls-remote failed: {(proc.stderr or proc.stdout).strip()}")
        first_line = (proc.stdout or "").strip().splitlines()
        if not first_line:
            raise RuntimeError(f"Remote ref {ref!r} not found on origin.")
        sha = first_line[0].split()[0]
    else:
        proc = subprocess.run(
            ["git", "rev-parse", branch],
            cwd=repo, capture_output=True, text=True, timeout=15,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"git rev-parse {branch!r} failed: {(proc.stderr or proc.stdout).strip()}")
        sha = (proc.stdout or "").strip()

    prev = routine.last_git_sha.strip()
    if not prev:
        return False, sha, ""
    if sha == prev:
        return False, sha, ""

    # Gather a readable commit summary between prev and sha when both are local.
    details: list[str] = [f"Branch `{branch}` moved from `{prev[:10]}` to `{sha[:10]}`."]
    log_proc = subprocess.run(
        ["git", "log", "--oneline", "-n", "30", f"{prev}..{sha}"],
        cwd=repo, capture_output=True, text=True, timeout=15,
    )
    if log_proc.returncode == 0 and log_proc.stdout.strip():
        details.append("New commits:\n" + log_proc.stdout.strip())
    stat_proc = subprocess.run(
        ["git", "diff", "--stat", f"{prev}..{sha}"],
        cwd=repo, capture_output=True, text=True, timeout=15,
    )
    if stat_proc.returncode == 0 and stat_proc.stdout.strip():
        details.append("Diff summary:\n" + stat_proc.stdout.strip())

    return True, sha, "\n\n".join(details)


def _run_command_step(routine: Routine, cwd: str | None) -> tuple[str, int]:
    """Run the routine's optional shell command inside the workspace sandbox."""
    from agent_knots.sandbox_tools import _policy_refusal, run_confined

    refused = _policy_refusal(routine.command)
    if refused:
        raise RuntimeError(refused)

    res = run_confined(
        routine.command,
        cwd,
        timeout=routine.command_timeout_s,
        max_output=_MAX_CMD_OUTPUT,
    )
    if "error" in res:
        raise RuntimeError(str(res["error"]))
    stdout = str(res.get("stdout") or "")
    stderr = str(res.get("stderr") or "")
    exit_code = int(res.get("exit_code", 0))
    combined = stdout
    if stderr:
        combined = f"{combined}\n[stderr]\n{stderr}".strip() if combined else f"[stderr]\n{stderr}"
    return combined, exit_code


def _expand_tool_allowlist(tools: list[str]) -> list[str]:
    """Expand UI tool names ('editor', 'shell') so both raw and sandboxed
    Strands tool names match ModeInterventionHandler."""
    out: list[str] = []
    for t in tools:
        name = t.strip()
        if not name:
            continue
        if name in ("editor", "editor_tool"):
            for alias in ("editor", "editor_tool"):
                if alias not in out:
                    out.append(alias)
        elif name in ("shell", "shell_tool"):
            for alias in ("shell", "shell_tool"):
                if alias not in out:
                    out.append(alias)
        elif name not in out:
            out.append(name)
    return out


def _resolve_agent_overrides(routine: Routine) -> dict[str, Any]:
    """Resolve optional provider/model overrides for the routine's agent step."""
    kwargs: dict[str, Any] = {}
    if routine.provider and routine.model:
        from agent_knots.provider import resolve_provider_profile

        cfg = resolve_provider_profile(routine.provider)
        if cfg is None:
            raise RuntimeError(f"No provider named {routine.provider!r}. See Settings → Models.")
        kwargs.update(model=routine.model, api_key=cfg.api_key, base_url=cfg.base_url)
    elif routine.provider:
        kwargs["provider"] = routine.provider
    elif routine.model:
        from agent_knots.provider import resolve_provider

        cfg = resolve_provider()
        kwargs.update(model=routine.model, api_key=cfg.api_key, base_url=cfg.base_url)
    return kwargs


async def _run_agent_step(
    session_manager: Any,
    routine: Routine,
    prompt_text: str,
) -> tuple[str, str, str]:
    """Execute the routine's agent step and return (session_id, reply_text, preserved_branch)."""
    mode = routine.agent_mode
    if mode == "read_only":
        advisory = True
        allowed_tools: list[str] | None = list(READ_ONLY_TOOLS)
    elif mode == "worktree":
        advisory = False
        allowed_tools = None
    elif mode == "custom":
        expanded = _expand_tool_allowlist(routine.allowed_tools)
        advisory = not bool(set(expanded) & WRITE_TOOLS)
        allowed_tools = expanded
    else:
        return "", "", ""

    provider_kwargs = _resolve_agent_overrides(routine)
    session = await session_manager.start(
        project_id=routine.project_id or None,
        mode="agent",
        role=f"routine:{routine.id}",
        advisory=advisory,
        allowed_tools=allowed_tools,
        task_description=prompt_text,
        **provider_kwargs,
    )

    try:
        if session._task is not None:
            await asyncio.wait_for(asyncio.shield(session._task), timeout=_AGENT_TIMEOUT_S)
    except TimeoutError as exc:
        await session_manager.stop(session.id)
        raise RuntimeError(f"Routine agent timed out after {int(_AGENT_TIMEOUT_S)}s.") from exc

    reply = "".join(
        e.message for e in session._history
        if e.type == EventType.MESSAGE and e.message
    ).strip()
    errors = [
        e.message for e in session._history
        if e.type == EventType.ERROR and e.message
    ]
    err = "\n".join(errors)
    sid = session.id

    # End the routine's ephemeral session so it doesn't linger in active agents;
    # its full transcript remains readable at /agent/{sid}.
    await session_manager.stop(sid)
    preserved_branch = session.branch or ""
    if err and not reply:
        raise RuntimeError(err)
    return sid, reply, preserved_branch


def _summarize_output(text: str, max_len: int = 200) -> str:
    clean = " ".join((text or "").split()).strip()
    if len(clean) <= max_len:
        return clean
    return clean[: max_len - 1] + "…"


async def _deliver_result(
    session_manager: Any,
    routine: Routine,
    run: RoutineRun,
    body_text: str,
    *,
    branch: str = "",
) -> list[str]:
    """Deliver the routine's output to Lead chat and/or Memory."""
    delivered: list[str] = []
    target = routine.delivery
    if target == "log_only":
        return delivered

    if target in ("lead", "both"):
        from agent_knots.session.lead import get_or_start_lead

        lead_sess, _ = await get_or_start_lead(session_manager, routine.project_id or None)
        header = f"[routine: {routine.name}] ({run.trigger_reason})"
        meta_bits = []
        if run.command_exit_code is not None:
            meta_bits.append(f"command exit {run.command_exit_code}")
        if run.session_id:
            meta_bits.append(f"session {run.session_id}")
        if branch:
            meta_bits.append(f"branch {branch}")
        facts = " · ".join(meta_bits)
        report = f"{header}\n{facts}\n{body_text}" if facts else f"{header}\n{body_text}"
        status = await session_manager.deliver(lead_sess.id, report, source="routine")
        if status != "gone":
            delivered.append(f"lead:{lead_sess.id}")

    if target in ("memory", "both"):
        from agent_knots.memory import service as memory_service
        from agent_knots.memory.store import SourceIn
        from agent_knots.storage import memory_store

        hint = f"{routine.name}: {_summarize_output(body_text, 140)}"
        summary = body_text[:1500]
        await asyncio.to_thread(
            memory_service.save,
            memory_store(),
            hint=hint,
            summary=summary,
            points=[],
            kind="fact",
            scope=routine.project_id,
            source=SourceIn(
                who=f"routine:{routine.name}",
                session_id=run.session_id,
                project_id=routine.project_id,
                label=routine.name,
            ),
            saved_by="curator",
        )
        delivered.append("memory")

    return delivered


async def run_routine(
    session_manager: Any,
    routine_id: str,
    *,
    reason: str = "manual",
    force: bool = True,
) -> RoutineRun:
    """Execute one routine now (called both by the scheduler loop and by
    manual 'Run now'). When `force=False` on a `git_poll` routine, skips
    execution if the watched ref has not changed."""
    from agent_knots.storage import routine_store

    store = routine_store()
    routine = store.get(routine_id)
    if routine is None:
        raise KeyError(f"Routine {routine_id!r} not found")

    if routine_id in _running_ids:
        raise RuntimeError(f"Routine {routine.name!r} is already running.")

    _running_ids.add(routine_id)
    now = time.time()
    git_context = ""

    try:
        # ── git_poll check ───────────────────────────────────────────────
        if routine.trigger_kind == "git_poll":
            try:
                changed, sha, git_context = await asyncio.to_thread(_check_git_poll, routine)
            except Exception as exc:
                run = RoutineRun(
                    id=new_run_id(),
                    routine_id=routine.id,
                    started_at=now,
                    finished_at=time.time(),
                    status="error",
                    trigger_reason=reason,
                    error=str(exc),
                )
                store.record_run(run)
                routine.last_run_at = now
                routine.last_status = "error"
                routine.next_run_at = compute_next_run(routine, after=time.time())
                store.save(routine)
                return run

            if sha and sha != routine.last_git_sha:
                routine.last_git_sha = sha

            if not changed and not force:
                # Baseline captured or no new commits — advance next poll quietly.
                routine.last_run_at = now
                routine.next_run_at = compute_next_run(routine, after=time.time())
                store.save(routine)
                return RoutineRun(
                    id=new_run_id(),
                    routine_id=routine.id,
                    started_at=now,
                    finished_at=time.time(),
                    status="skipped",
                    trigger_reason=reason,
                    summary="No new commits.",
                )

        run = RoutineRun(
            id=new_run_id(),
            routine_id=routine.id,
            started_at=now,
            status="running",
            trigger_reason=reason,
        )
        store.record_run(run)

        try:
            cwd = _resolve_workspace_dir(routine.project_id)

            # ── optional command step ────────────────────────────────────
            if routine.command.strip():
                cmd_out, exit_code = await asyncio.to_thread(_run_command_step, routine, cwd)
                run.command_output = cmd_out
                run.command_exit_code = exit_code

            # ── optional agent step ──────────────────────────────────────
            agent_reply = ""
            preserved_branch = ""
            if routine.agent_mode != "none":
                prompt_parts: list[str] = [f"Routine: {routine.name}"]
                if routine.prompt.strip():
                    prompt_parts.append(routine.prompt.strip())
                if git_context:
                    prompt_parts.append(f"Git changes detected:\n{git_context}")
                if routine.command.strip():
                    prompt_parts.append(
                        f"Shell command `{routine.command.strip()}` exited with code {run.command_exit_code}:\n"
                        f"```\n{run.command_output or '(no output)'}\n```"
                    )
                prompt_text = "\n\n".join(prompt_parts)
                sid, agent_reply, preserved_branch = await _run_agent_step(session_manager, routine, prompt_text)
                run.session_id = sid

            # ── assemble output & deliver ────────────────────────────────
            if agent_reply:
                output = agent_reply
            elif run.command_output:
                output = f"Command `{routine.command.strip()}` (exit {run.command_exit_code}):\n{run.command_output}"
            elif git_context:
                output = git_context
            else:
                output = f"Command `{routine.command.strip()}` completed with exit code {run.command_exit_code}."

            run.output = output
            run.summary = _summarize_output(output)

            if routine.agent_mode == "none" and run.command_exit_code not in (None, 0):
                run.status = "error"
                run.error = f"Command exited with code {run.command_exit_code}"
            else:
                run.status = "ok"

            run.delivered_to = await _deliver_result(
                session_manager, routine, run, output, branch=preserved_branch,
            )
            run.finished_at = time.time()
            store.update_run(run)

        except Exception as exc:
            run.status = "error"
            run.error = str(exc)
            run.summary = _summarize_output(f"Error: {exc}")
            run.finished_at = time.time()
            store.update_run(run)

        # Update schedule bookkeeping (one-shot auto-disables after firing).
        routine.last_run_at = now
        routine.last_status = run.status
        if routine.trigger_kind == "once" and reason != "manual":
            routine.enabled = False
            routine.next_run_at = None
        else:
            routine.next_run_at = compute_next_run(routine, after=time.time())
        store.save(routine)
        return run
    finally:
        _running_ids.discard(routine_id)


async def tick_due_routines(
    session_manager: Any,
    *,
    now: float | None = None,
) -> list[RoutineRun]:
    """Check and fire every enabled routine whose next_run_at <= now."""
    from agent_knots.storage import routine_store

    store = routine_store()
    due = store.due(now=now)
    runs: list[RoutineRun] = []
    for routine in due:
        if routine.id in _running_ids:
            continue
        reason = "git_poll" if routine.trigger_kind == "git_poll" else "scheduled"
        try:
            run = await run_routine(session_manager, routine.id, reason=reason, force=False)
            runs.append(run)
        except Exception:
            logger.exception("Routine %s (%s) failed during scheduler tick", routine.id, routine.name)
    return runs


async def scheduler_loop(session_manager: Any, *, interval_s: float = 30.0) -> None:
    """Background loop wired into FastAPI lifespan to fire due routines."""
    while True:
        try:
            await asyncio.sleep(interval_s)
            await tick_due_routines(session_manager)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Scheduler loop tick failed")
