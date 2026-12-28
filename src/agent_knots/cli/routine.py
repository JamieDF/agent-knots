"""`agent-knots routine` subcommands."""

from __future__ import annotations

import asyncio
import time

import typer

from agent_knots.config import sessions_dir, vault_dir
from agent_knots.scheduler import Routine, describe_cron, new_routine_id
from agent_knots.scheduler.runner import run_routine
from agent_knots.scheduler.store import compute_next_run
from agent_knots.storage import routine_store

routine_app = typer.Typer(
    name="routine",
    help="Manage scheduled routines (cron, one-shot, git-poll).",
    no_args_is_help=True,
)


@routine_app.command("list")
def list_routines(
    project: str = typer.Option("", "--project", "-p", help="Filter by workspace ID."),
) -> None:
    """List scheduled routines."""
    items = routine_store().list(project_id=project or None)
    if not items:
        typer.echo("No routines configured.")
        return
    for r in items:
        state = "on " if r.enabled else "off"
        sched = describe_cron(r.cron_expr) if r.trigger_kind == "cron" else r.trigger_kind
        scope = r.project_id or "global"
        typer.echo(f"{r.id}  [{state}]  {r.name}  ({scope} · {sched} · {r.agent_mode} → {r.delivery})")


@routine_app.command("create")
def create_routine(
    name: str = typer.Argument(..., help="Routine name."),
    cron: str = typer.Option("0 9 * * *", "--cron", help="5-field cron expression."),
    trigger: str = typer.Option("cron", "--trigger", help="cron | once | git_poll"),
    project: str = typer.Option("", "--project", "-p", help="Workspace ID (empty = global)."),
    prompt: str = typer.Option("", "--prompt", help="Prompt for the agent step."),
    command: str = typer.Option("", "--command", help="Optional shell command."),
    agent_mode: str = typer.Option("read_only", "--agent-mode", help="none | read_only | worktree | custom"),
    delivery: str = typer.Option("lead", "--delivery", help="lead | memory | both | log_only"),
    poll_minutes: int = typer.Option(15, "--poll-minutes", help="Poll interval for git_poll."),
) -> None:
    """Create a scheduled routine."""
    r = Routine(
        id=new_routine_id(),
        name=name.strip(),
        project_id=project.strip(),
        trigger_kind=trigger,
        cron_expr=cron,
        poll_interval_minutes=poll_minutes,
        command=command,
        agent_mode=agent_mode,
        prompt=prompt,
        delivery=delivery,
    )
    try:
        routine_store().create(r)
    except ValueError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"Created routine {r.id}: {r.name}")


@routine_app.command("enable")
def enable_routine(routine_id: str = typer.Argument(..., help="Routine ID.")) -> None:
    """Enable a routine."""
    store = routine_store()
    r = store.get(routine_id)
    if r is None:
        typer.echo(f"Routine {routine_id!r} not found.", err=True)
        raise typer.Exit(1)
    r.enabled = True
    r.next_run_at = compute_next_run(r, after=time.time())
    store.save(r)
    typer.echo(f"Enabled {r.id} ({r.name}).")


@routine_app.command("disable")
def disable_routine(routine_id: str = typer.Argument(..., help="Routine ID.")) -> None:
    """Disable a routine."""
    store = routine_store()
    r = store.get(routine_id)
    if r is None:
        typer.echo(f"Routine {routine_id!r} not found.", err=True)
        raise typer.Exit(1)
    r.enabled = False
    r.next_run_at = None
    store.save(r)
    typer.echo(f"Disabled {r.id} ({r.name}).")


@routine_app.command("delete")
def delete_routine(routine_id: str = typer.Argument(..., help="Routine ID.")) -> None:
    """Delete a routine and its run history."""
    if not routine_store().delete(routine_id):
        typer.echo(f"Routine {routine_id!r} not found.", err=True)
        raise typer.Exit(1)
    typer.echo(f"Deleted routine {routine_id}.")


@routine_app.command("run")
def run_routine_now(routine_id: str = typer.Argument(..., help="Routine ID.")) -> None:
    """Run a routine immediately."""
    from agent_knots.session.manager import SessionManager
    from agent_knots.vault.store import VaultStore

    mgr = SessionManager(sessions_dir=sessions_dir(), vault=VaultStore(vault_dir()))
    try:
        run = asyncio.run(run_routine(mgr, routine_id, reason="manual", force=True))
    except KeyError:
        typer.echo(f"Routine {routine_id!r} not found.", err=True)
        raise typer.Exit(1) from None
    except Exception as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"[{run.status}] {run.summary}")
    if run.error:
        typer.echo(f"Error: {run.error}", err=True)
        raise typer.Exit(1)
