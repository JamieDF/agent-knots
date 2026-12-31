"""Workflow stage entry gate evaluation and on-enter action execution."""

from __future__ import annotations

import asyncio
import logging
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_knots.gitutil import task_branch, worktree_for_branch
from agent_knots.task.models import ProgressEntry, Task
from agent_knots.workflows.models import Stage, stage_for_status
from agent_knots.workflows.store import WorkflowStore

logger = logging.getLogger(__name__)
_MAX_GATE_OUTPUT = 4_000


@dataclass
class GateCheckResult:
    key: str
    label: str
    passed: bool
    detail: str = ""
    output: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "passed": self.passed,
            "detail": self.detail,
            "output": self.output,
        }


@dataclass
class GateEvaluation:
    stage_key: str
    stage_label: str
    target_status: str
    passed: bool
    checks: list[GateCheckResult] = field(default_factory=list)
    overridable: bool = True

    @property
    def failed_checks(self) -> list[GateCheckResult]:
        return [c for c in self.checks if not c.passed]

    def summary_message(self) -> str:
        failed = self.failed_checks
        if not failed:
            return f"All entry gates for {self.stage_label} passed."
        reasons = "; ".join(
            f"{c.label} ({c.detail})" if c.detail else c.label
            for c in failed
        )
        return f"Blocked by {self.stage_label} stage gate(s): {reasons}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage_key": self.stage_key,
            "stage_label": self.stage_label,
            "target_status": self.target_status,
            "passed": self.passed,
            "overridable": self.overridable,
            "message": self.summary_message(),
            "checks": [c.to_dict() for c in self.checks],
        }


class StageGateError(ValueError):
    """Raised when one or more configured workflow stage entry gates fail.

    Subclasses ValueError so existing callers catching ValueError still
    handle refusals cleanly, while API routes can return the structured
    `evaluation` payload for UI display and optional human override.
    """

    def __init__(self, evaluation: GateEvaluation) -> None:
        super().__init__(evaluation.summary_message())
        self.evaluation = evaluation


def resolve_task_workdir(task: Task) -> tuple[Path | None, str]:
    """Return (working_dir, base_branch) for a task: its branch worktree if
    checked out, else its workspace repository folder, else (None, '')."""
    if not task.project:
        return None, ""
    from agent_knots.storage import project_store

    proj = project_store().get(task.project)
    if proj is None or not proj.repository:
        return None, ""
    repo = Path(proj.repository)
    if not repo.is_dir():
        return None, ""
    base = proj.default_branch or "main"
    if (repo / ".git").exists():
        wt = worktree_for_branch(repo, task_branch(task))
        if wt is not None and wt.is_dir():
            return wt, base
    return repo, base


def _check_branch_up_to_date(workdir: Path | None, base_branch: str) -> GateCheckResult:
    label = f"Branch up to date with {base_branch or 'base'}"
    if workdir is None or not (workdir / ".git").exists():
        return GateCheckResult("require_branch_up_to_date", label, True, "No git repository — skipped.")

    base = base_branch or "main"
    verify = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", base],
        cwd=workdir, capture_output=True, text=True, timeout=15,
    )
    if verify.returncode != 0:
        return GateCheckResult("require_branch_up_to_date", label, True, f"Base branch {base!r} not found — skipped.")

    anc = subprocess.run(
        ["git", "merge-base", "--is-ancestor", base, "HEAD"],
        cwd=workdir, capture_output=True, text=True, timeout=15,
    )
    if anc.returncode == 0:
        return GateCheckResult("require_branch_up_to_date", label, True, f"HEAD includes latest {base}.")

    behind = subprocess.run(
        ["git", "rev-list", "--count", f"HEAD..{base}"],
        cwd=workdir, capture_output=True, text=True, timeout=15,
    )
    count = (behind.stdout or "").strip() or "?"
    return GateCheckResult(
        "require_branch_up_to_date",
        label,
        False,
        f"Branch is {count} commit(s) behind {base}. Rebase or merge {base} first.",
    )


def _check_clean_worktree(workdir: Path | None) -> GateCheckResult:
    label = "Working tree is clean"
    if workdir is None or not (workdir / ".git").exists():
        return GateCheckResult("require_clean_worktree", label, True, "No git repository — skipped.")
    proc = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=workdir, capture_output=True, text=True, timeout=15,
    )
    lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
    if not lines:
        return GateCheckResult("require_clean_worktree", label, True, "No uncommitted changes.")
    preview = ", ".join(ln[3:].strip() for ln in lines[:4])
    extra = f" (+{len(lines) - 4} more)" if len(lines) > 4 else ""
    return GateCheckResult(
        "require_clean_worktree",
        label,
        False,
        f"{len(lines)} uncommitted file(s): {preview}{extra}",
        output="\n".join(lines[:20]),
    )


def _check_test_command(command: str, timeout_s: int, workdir: Path | None) -> GateCheckResult:
    from agent_knots.sandbox_tools import _policy_refusal, run_confined

    label = f"Command passes: `{command}`"
    refused = _policy_refusal(command)
    if refused:
        return GateCheckResult("test_command", label, False, refused)

    res = run_confined(
        command,
        str(workdir) if workdir is not None else None,
        timeout=timeout_s,
        max_output=_MAX_GATE_OUTPUT,
        kill_leftovers=True,
    )
    if "error" in res:
        return GateCheckResult("test_command", label, False, str(res["error"]))
    exit_code = int(res.get("exit_code", 0))
    stdout = str(res.get("stdout") or "").strip()
    stderr = str(res.get("stderr") or "").strip()
    combined = f"{stdout}\n{stderr}".strip() if (stdout and stderr) else (stdout or stderr)
    if exit_code == 0:
        return GateCheckResult("test_command", label, True, "Exited with code 0.", output=combined[:1000])
    return GateCheckResult(
        "test_command",
        label,
        False,
        f"Exited with code {exit_code}.",
        output=combined[:_MAX_GATE_OUTPUT],
    )


def evaluate_stage_gates(
    task: Task,
    target_status: str,
    *,
    task_store_instance: Any = None,
) -> GateEvaluation:
    """Evaluate all configured entry gates for moving `task` into `target_status`."""
    workflow = WorkflowStore().for_project(task.project)
    old_stage = stage_for_status(workflow.stages, task.status.value)
    new_stage = stage_for_status(workflow.stages, target_status)
    if new_stage is None:
        return GateEvaluation("", target_status, target_status, True, [])
    if old_stage is not None and old_stage.key == new_stage.key:
        return GateEvaluation(new_stage.key, new_stage.label, target_status, True, [])

    gates = new_stage.gates
    if not gates.has_any():
        return GateEvaluation(new_stage.key, new_stage.label, target_status, True, [])

    checks: list[GateCheckResult] = []
    workdir, base_branch = resolve_task_workdir(task)

    if gates.require_criteria_met:
        unmet = task.unmet_criteria()
        if not unmet:
            checks.append(GateCheckResult(
                "require_criteria_met",
                "All acceptance criteria met",
                True,
                f"{len(task.acceptance_criteria)}/{len(task.acceptance_criteria)} met."
                if task.acceptance_criteria else "No acceptance criteria defined.",
            ))
        else:
            checks.append(GateCheckResult(
                "require_criteria_met",
                "All acceptance criteria met",
                False,
                f"{len(unmet)} unmet: {', '.join(unmet[:3])}" + ("…" if len(unmet) > 3 else ""),
            ))

    if gates.require_deps_done:
        if task_store_instance is None:
            from agent_knots.storage import task_store

            task_store_instance = task_store()
        unmet_deps = task_store_instance.unmet_dependencies(task)
        if not unmet_deps:
            checks.append(GateCheckResult(
                "require_deps_done",
                "All dependencies done",
                True,
                "All dependencies finished." if task.dependencies else "No dependencies.",
            ))
        else:
            blockers = ", ".join(f"{t.id} ({t.title})" for t in unmet_deps[:3])
            checks.append(GateCheckResult(
                "require_deps_done",
                "All dependencies done",
                False,
                f"Waiting on: {blockers}",
            ))

    if gates.require_branch_up_to_date:
        checks.append(_check_branch_up_to_date(workdir, base_branch))

    if gates.require_clean_worktree:
        checks.append(_check_clean_worktree(workdir))

    if gates.test_command.strip():
        checks.append(_check_test_command(gates.test_command.strip(), gates.test_timeout_s, workdir))

    passed = all(c.passed for c in checks)
    return GateEvaluation(
        stage_key=new_stage.key,
        stage_label=new_stage.label,
        target_status=target_status,
        passed=passed,
        checks=checks,
        overridable=True,
    )


async def _execute_on_enter_actions(
    session_manager: Any,
    stage: Stage,
    old_status: str,
    task: Task,
) -> None:
    """Background execution for stage on-enter actions (shell, Lead notify, routine)."""
    actions = stage.on_enter
    if not actions.has_any():
        return

    # 1. Optional shell command (logged to task progress)
    if actions.shell_command.strip():
        try:
            workdir, _ = resolve_task_workdir(task)
            res = await asyncio.to_thread(
                _check_test_command, actions.shell_command.strip(), actions.shell_timeout_s, workdir,
            )
            from agent_knots.storage import task_store

            status_tag = "ok" if res.passed else "failed"
            summary = f"[workflow:{stage.label}] `{actions.shell_command.strip()}` ({status_tag}): {res.detail}"
            if res.output:
                summary += f"\n{res.output[:600]}"
            task_store().log_progress(
                task.id,
                ProgressEntry(
                    timestamp=time.time(),
                    entry=summary,
                    caller=f"workflow:{stage.key}",
                ),
            )
        except Exception:
            logger.exception("On-enter shell command failed for task %s stage %s", task.id, stage.key)

    # 2. Optional Lead chat notification
    if actions.notify_lead and session_manager is not None:
        try:
            from agent_knots.session.lead import get_or_start_lead

            lead_sess, _ = await get_or_start_lead(session_manager, task.project or None)
            header = f"[workflow: {stage.label}] Task {task.id} “{task.title}” moved {old_status} → {task.status.value}"
            lines = [header]
            if actions.notify_message.strip():
                lines.append(actions.notify_message.strip())
            elif task.progress:
                lines.append(f"Latest note: {task.progress[-1].entry[:240]}")
            await session_manager.deliver(lead_sess.id, "\n".join(lines), source="workflow")
        except Exception:
            logger.exception("On-enter Lead notification failed for task %s stage %s", task.id, stage.key)

    # 3. Optional Routine trigger
    if actions.routine_id.strip() and session_manager is not None:
        try:
            from agent_knots.scheduler.runner import run_routine
            from agent_knots.storage import routine_store

            if routine_store().get(actions.routine_id.strip()) is not None:
                await run_routine(
                    session_manager,
                    actions.routine_id.strip(),
                    reason=f"stage:{stage.key}",
                    force=True,
                )
        except Exception:
            logger.exception("On-enter routine %s failed for task %s", actions.routine_id, task.id)


def schedule_stage_on_enter_actions(
    session_manager: Any,
    old_status: str,
    new_status: str,
    task: Task,
) -> None:
    """Schedule any configured on-enter actions (shell, Lead notify, routine)
    when a task moves into a new workflow stage."""
    workflow = WorkflowStore().for_project(task.project)
    old_stage = stage_for_status(workflow.stages, old_status)
    new_stage = stage_for_status(workflow.stages, new_status)
    if new_stage is None or (old_stage is not None and old_stage.key == new_stage.key):
        return
    if not new_stage.on_enter.has_any():
        return
    try:
        asyncio.get_running_loop().create_task(
            _execute_on_enter_actions(session_manager, new_stage, old_status, task)
        )
    except RuntimeError:
        # No running event loop (e.g. synchronous CLI/unit test without loop).
        pass
