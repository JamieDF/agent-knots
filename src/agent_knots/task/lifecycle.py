"""Side effects of a task's status transition — auto-stopping finished
sessions and firing configured role triggers.

Extracted from the web routes so both the human-facing PATCH endpoint
and the agent-facing task tools (task/tools.py) can trigger the same
behavior. Previously only the PATCH route did — an agent marking its
own task review/done/abandoned via update_task_status/log_progress
(the normal way an autonomous builder actually finishes) never fired
either, since those tools had no SessionManager reference and called
TaskStore directly. See task/tools.py's make_session_aware_task_tools
for how the agent-tool path now reaches these.
"""

from __future__ import annotations

import asyncio
from typing import Any

from agent_knots.task.models import Task
from agent_knots.workflows.models import Trigger, stage_for_status
from agent_knots.workflows.store import WorkflowStore


async def maybe_pause_or_stop_finished_sessions(
    session_manager: Any, new_status: str, task: Task,
) -> None:
    """React to a task leaving active work: pause on review, stop on
    done/abandoned. Otherwise nothing else ever stops a finished
    session, and its git branch / auto-provisioned workdir just sit
    there.

    review pauses rather than stops — set_autonomous(False) interrupts
    the current turn and switches to assistant mode, but the session
    stays alive in SessionManager._sessions with its full thread
    intact. This is what lets the Review screen's reject flow resume
    the *same* conversation (set_mode back to "agent" + send() the
    reviewer's feedback) instead of losing all context and having to
    start a fresh session. done/abandoned still do a real stop() —
    that round of work is genuinely over, and a stop() is what leaves
    the wastebin tombstone (with the full history) for later review.

    Safe to call even when one of the matching sessions is the caller's
    own currently-running session (the agent-tool path does exactly
    this) — SessionManager.stop() cancels session._task, and as long as
    this coroutine itself is running as a *different* asyncio Task than
    the one being stopped, cancelling it from here is a normal cross-task
    cancellation, not a task awaiting itself. See task/tools.py's
    _deferred_status_side_effects for why that distinction matters.
    set_autonomous()'s interrupt() has the same property.
    """
    if new_status == "review":
        for session in [s for s in session_manager.active if s.task_id == task.id]:
            await session_manager.set_autonomous(session.id, False)
            # Release idle containers while waiting in Review — all work lives
            # on the host bind-mounted worktree/folder and the container
            # transparently recreates if the reviewer requests changes.
            if getattr(session, "_container", None) is not None:
                await session._container.suspend()
        if task.project:
            from agent_knots.workflows.dispatcher import schedule_dispatch_soon

            schedule_dispatch_soon(session_manager, task.project)
        return
    if new_status not in ("done", "abandoned"):
        return
    for session in [s for s in session_manager.active if s.task_id == task.id]:
        await session_manager.stop(session.id)
    if task.project:
        from agent_knots.workflows.dispatcher import schedule_dispatch_soon

        schedule_dispatch_soon(session_manager, task.project)


def maybe_fire_role_triggers(
    session_manager: Any, old_status: str, new_status: str, task: Task,
) -> None:
    """Auto-start a session for any enabled default-agent role whose
    trigger matches this status transition, in the workflow the task's
    workspace uses (Workflows screen)."""
    workflow = WorkflowStore().for_project(task.project)
    stages = workflow.stages
    old_stage = stage_for_status(stages, old_status)
    new_stage = stage_for_status(stages, new_status)
    if old_stage is None or new_stage is None or old_stage.key == new_stage.key:
        return

    # Independent checks, not if/elif — tasks now start in Draft by
    # default, so a single PATCH can jump straight from draft to
    # in_progress (skipping Open entirely) and should fire *both*
    # the leaves-draft and is-started triggers, not just one.
    triggers: list[Trigger] = []
    if old_stage.key == "draft" and new_stage.key != "draft":
        triggers.append(Trigger.LEAVES_DRAFT)
    if new_stage.key == "in_progress":
        triggers.append(Trigger.IS_STARTED)
    if new_stage.key == "review":
        triggers.append(Trigger.ENTERS_REVIEW)

    from agent_knots.workflows.gates import schedule_stage_on_enter_actions

    schedule_stage_on_enter_actions(session_manager, old_status, new_status, task)

    for trigger in triggers:
        for role in [r for r in workflow.roles if r.enabled and r.trigger == trigger]:
            asyncio.create_task(session_manager.start(
                mode="agent",
                model=role.model,
                system_prompt=role.prompt,
                task_id=task.id,
                task_description=f"({role.name}) {task.title}",
                # task.project is the workspace this task belongs to —
                # without it, a role-fired session gets no working
                # directory at all.
                project_id=task.project or None,
                advisory=role.advisory,
                # Only an advisory role is tool-restricted — the writer
                # keeps the full default tool set.
                allowed_tools=role.tools if role.advisory else None,
                role=role.key,
            ))


def describe_task_edit(before: Task, after: Task) -> str:
    """What changed in a task, written for the agent working on it.
    "" when nothing an agent would act on changed."""
    lines: list[str] = []

    def listed(label: str, old: list[str], new: list[str]) -> None:
        for item in new:
            if item not in old:
                lines.append(f"- {label} added: {item}")
        for item in old:
            if item not in new:
                lines.append(f"- {label} removed: {item}")

    if before.title != after.title:
        lines.append(f'- title: "{before.title}" → "{after.title}"')
    if before.description != after.description:
        lines.append("- the description changed")
    listed("acceptance criterion", before.acceptance_criteria, after.acceptance_criteria)
    listed("out of scope", before.out_of_scope, after.out_of_scope)
    listed("step", [s.title for s in before.steps], [s.title for s in after.steps])
    listed("dependency", before.dependencies, after.dependencies)
    listed("credential", before.required_credentials, after.required_credentials)
    if before.priority != after.priority:
        lines.append(f"- priority: {before.priority.value} → {after.priority.value}")
    if before.review_gate != after.review_gate:
        lines.append(f"- review: {before.review_gate.value} → {after.review_gate.value}")
    if not lines:
        return ""
    return (
        f'[task edited] The user changed task {after.id} "{after.title}" while you were '
        "working on it:\n" + "\n".join(lines) + "\n"
        "Carry on against the task as it now stands; read_task has the full current version."
    )


def mark_waiting_on_user(session: Any, question: str, options: list[str] | None) -> bool:
    """An agent working a task has asked the user something and is now
    stuck until they answer: show its task as Blocked, with the question
    as the blocker, so the Tasks list and task page count it as waiting
    on you. Only an in-progress task moves (a task in review, say, keeps
    its status) and only for the task's own writer, not an advisory
    agent such as a reviewer. True if the task was moved.

    Never raises: bookkeeping must not stop the question being asked."""
    from agent_knots.storage import task_store
    from agent_knots.task.models import Blocker, ProgressEntry, TaskStatus

    task_id = getattr(session, "task_id", None)
    if not task_id or getattr(session, "advisory", False):
        return False
    try:
        store = task_store()
        task = store.get(task_id)
        if task is None or task.status != TaskStatus.IN_PROGRESS:
            return False
        store.log_progress(task_id, ProgressEntry(
            status=TaskStatus.BLOCKED,
            entry=f"Waiting on you: {question}",
            blocker=Blocker(description=question, question=question, options=list(options or [])),
            caller=f"agent:{getattr(session, 'name', '') or session.id}",
        ))
        return True
    except Exception:
        return False


def clear_waiting_on_user(
    session: Any, answer: str, question: str = "", *, cancelled: bool = False,
) -> None:
    """The user answered or the wait was cancelled: put the task back to
    in progress, but only if it is still Blocked on this question. Someone may
    have moved it on meanwhile, or logged a different blocker since; either
    stands. With
    no question given, any trailing blocker counts. Never raises."""
    from agent_knots.storage import task_store
    from agent_knots.task.models import ProgressEntry, TaskStatus

    task_id = getattr(session, "task_id", None)
    if not task_id:
        return
    try:
        store = task_store()
        task = store.get(task_id)
        if task is None or task.status != TaskStatus.BLOCKED:
            return
        blocker = task.progress[-1].blocker if task.progress else None
        if blocker is None or (question and blocker.question != question):
            return
        store.log_progress(task_id, ProgressEntry(
            status=TaskStatus.IN_PROGRESS,
            entry=(
                "Cancelled; back in progress." if cancelled
                else "You answered; back in progress."
            ),
            resolution="" if cancelled else answer,
            caller="agent-knots" if cancelled else "human",
        ))
    except Exception:
        return
