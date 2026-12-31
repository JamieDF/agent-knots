"""Automatic task queue dispatcher for opt-in workspaces.

When a workspace has ``auto_assign=True`` and capacity available
(``max_concurrent``), this module drains ``open`` tasks marked
``auto_dispatch=True`` ("Good to go") in priority order (urgent > high >
medium > low), breaking ties oldest-first (``created_at`` ascending).

For each eligible task whose dependencies are done and whose workflow
``in_progress`` entry gates pass:
  1. Transitions the task ``open -> in_progress`` as ``actor="agent"``
     (enforcing all configured stage gates strictly).
  2. Runs any configured ``in_progress`` on-enter workflow actions.
  3. Starts the workflow's enabled ``IS_STARTED`` role(s) (e.g. Builder),
     or a standard autonomous writer session if no ``IS_STARTED`` role is
     enabled.

If starting the session fails (for example, no provider configured), the
task is rolled back to ``open`` so it isn't stranded in ``in_progress``
without an agent.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from agent_knots.storage import project_store, task_store
from agent_knots.task.models import Priority, Task, TaskStatus
from agent_knots.task.store import TaskStore
from agent_knots.workflows.gates import StageGateError, schedule_stage_on_enter_actions
from agent_knots.workflows.models import Trigger
from agent_knots.workflows.store import WorkflowStore

logger = logging.getLogger(__name__)

_PRIORITY_RANK: dict[Priority, int] = {
    Priority.URGENT: 0,
    Priority.HIGH: 1,
    Priority.MEDIUM: 2,
    Priority.LOW: 3,
}

# Serialises dispatch sweeps inside the process so concurrent triggers
# (periodic tick + task finished + user toggled ready) never double-pick
# the same task or overshoot max_concurrent.
_dispatch_lock = asyncio.Lock()


def count_active_workspace_writers(
    session_manager: Any,
    project_id: str,
    store: TaskStore | None = None,
) -> tuple[int, set[str]]:
    """Return ``(active_writer_count, occupied_task_ids)`` for a workspace.

    Advisory sessions (e.g. Reviewers, Planners) and the workspace Lead
    never consume worker capacity slots. Writer sessions whose task has
    already moved into ``review``, ``done``, or ``abandoned`` also do not
    consume an active worker slot — pausing a writer for Review frees up
    capacity for the next queued task — though their task ID is still
    recorded in ``occupied_task_ids`` so we never spawn a duplicate writer
    on the same task.
    """
    tstore = store or task_store()
    active_writers = 0
    occupied_tasks: set[str] = set()

    for s in list(getattr(session_manager, "active", []) or []):
        if getattr(s, "project_id", None) != project_id:
            continue
        if getattr(s, "advisory", False) or getattr(s, "role", "") == "lead":
            continue

        task_id = getattr(s, "task_id", None)
        if task_id:
            occupied_tasks.add(task_id)
            task = tstore.get(task_id)
            if task is not None and task.status in (
                TaskStatus.REVIEW,
                TaskStatus.DONE,
                TaskStatus.ABANDONED,
            ):
                continue
        active_writers += 1

    return active_writers, occupied_tasks


async def _start_worker_for_task(session_manager: Any, task: Task) -> None:
    """Start the workflow's enabled IS_STARTED role(s), or a default writer."""
    workflow = WorkflowStore().for_project(task.project)
    started_roles = [
        r for r in workflow.roles
        if r.enabled and r.trigger == Trigger.IS_STARTED
    ]

    if started_roles:
        for role in started_roles:
            await session_manager.start(
                mode="agent",
                model=role.model,
                system_prompt=role.prompt,
                task_id=task.id,
                task_description=f"({role.name}) {task.title}",
                project_id=task.project or None,
                advisory=role.advisory,
                allowed_tools=role.tools if role.advisory else None,
                role=role.key,
            )
    else:
        await session_manager.start(
            mode="agent",
            task_id=task.id,
            task_description=f"Work on task {task.id}: {task.title}",
            project_id=task.project or None,
        )


def _eligible_tasks(
    project_id: str,
    occupied_tasks: set[str],
    store: TaskStore,
) -> list[Task]:
    """Open tasks marked auto_dispatch=True in priority then FIFO order."""
    tasks = store.list(status=TaskStatus.OPEN.value, project=project_id)
    candidates = [
        t for t in tasks
        if t.auto_dispatch and t.id not in occupied_tasks
    ]
    candidates.sort(
        key=lambda t: (_PRIORITY_RANK.get(t.priority, 2), t.created_at),
    )
    return candidates


async def dispatch_workspace(session_manager: Any, project_id: str) -> list[str]:
    """Dispatch ready ``open`` tasks for a single workspace up to its cap.

    Returns the list of task IDs started in this pass.
    """
    if session_manager is None or not project_id:
        return []

    async with _dispatch_lock:
        ws = project_store().get(project_id)
        if ws is None or ws.archived or not ws.auto_assign:
            return []

        cap = max(0, int(ws.max_concurrent or 0))
        if cap == 0:
            return []

        store = task_store()
        active_writers, occupied_tasks = count_active_workspace_writers(
            session_manager, project_id, store,
        )
        free_slots = max(0, cap - active_writers)
        if free_slots <= 0:
            return []

        dispatched: list[str] = []
        for task in _eligible_tasks(project_id, occupied_tasks, store):
            if len(dispatched) >= free_slots:
                break
            if store.unmet_dependencies(task):
                continue

            try:
                updated = await asyncio.to_thread(
                    store.set_status,
                    task.id,
                    TaskStatus.IN_PROGRESS,
                    actor="agent",
                )
            except (StageGateError, ValueError) as exc:
                logger.debug(
                    "Auto-dispatch skipped task %s (%s): %s",
                    task.id, project_id, exc,
                )
                continue

            try:
                await _start_worker_for_task(session_manager, updated)
            except Exception as exc:
                logger.warning(
                    "Auto-dispatch failed to start session for task %s (%s): %s",
                    task.id, project_id, exc,
                )
                # Roll back so the task doesn't sit stranded in in_progress
                # without an agent.
                try:
                    await asyncio.to_thread(
                        store.set_status,
                        task.id,
                        TaskStatus.OPEN,
                        actor="agent",
                    )
                except Exception:
                    pass
                continue

            schedule_stage_on_enter_actions(
                session_manager, TaskStatus.OPEN.value, TaskStatus.IN_PROGRESS.value, updated,
            )
            dispatched.append(task.id)
            occupied_tasks.add(task.id)

        return dispatched


async def dispatch_all_workspaces(session_manager: Any) -> list[str]:
    """Run one dispatch sweep across every opt-in, non-archived workspace."""
    if session_manager is None:
        return []
    started: list[str] = []
    for ws in project_store().list():
        if ws.archived or not ws.auto_assign:
            continue
        started.extend(await dispatch_workspace(session_manager, ws.id))
    return started


def schedule_dispatch_soon(
    session_manager: Any,
    project_id: str | None = None,
    *,
    loop: asyncio.AbstractEventLoop | None = None,
) -> None:
    """Fire-and-forget dispatch check after a task or workspace state change.

    Safe to call from either an async route/coroutine or a worker thread
    (passing ``loop``). Silently no-ops if there is no session manager or
    running event loop (e.g. CLI commands or unit tests without a loop).
    """
    if session_manager is None:
        return

    async def _run() -> None:
        try:
            if project_id:
                await dispatch_workspace(session_manager, project_id)
            else:
                await dispatch_all_workspaces(session_manager)
        except Exception:
            logger.exception("Scheduled auto-dispatch failed")

    if loop is not None:
        try:
            asyncio.run_coroutine_threadsafe(_run(), loop)
        except RuntimeError:
            pass
        return

    try:
        running_loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    running_loop.create_task(_run())


async def dispatcher_loop(
    session_manager: Any,
    *,
    interval_s: float = 15.0,
) -> None:
    """Periodic background sweep for opt-in auto-dispatch workspaces."""
    while True:
        try:
            await asyncio.sleep(interval_s)
            await dispatch_all_workspaces(session_manager)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Auto-dispatcher sweep failed")
