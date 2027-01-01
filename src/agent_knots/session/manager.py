"""Session lifecycle management.

A Session wraps a running Strands Agent. The SessionManager handles
creating, tracking, and tearing down sessions. Strands hook events are
translated into agent-knots Event objects and pushed onto an asyncio.Queue
for consumption by the cockpit UIs (TUI + web).
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from agent_knots.events import Event, EventType, ToolCall, ToolResult
from agent_knots.gitutil import (
    BranchResult,
    adhoc_branch_name,
    branch_exists,
    current_branch,
    delete_branch_if_empty_async,
    ensure_session_branch_async,
    ensure_worktree_async,
    is_dirty,
    is_linked_worktree,
    is_repo,
    remove_worktree_if_empty_async,
    session_branch_name,
    task_branch,
    task_branch_name,
    unique_branch_name,
    worktree_for_branch,
    worktree_path,
)
from agent_knots.vault.store import VaultStore

logger = logging.getLogger(__name__)

CANCEL_GRACE_SECONDS = 1.0


class CancelKind(Enum):
    """Session._cancel_kind's three states — collapses what used to be
    two independent booleans (_cancelled, _interrupt_only) into one
    tri-state, since "not cancelled" / "cancelled, session ending" /
    "cancelled, session staying alive" were never actually four
    independent combinations — _interrupt_only was only ever meaningful
    when _cancelled was also True."""

    NONE = "none"
    INTERRUPT = "interrupt"  # current turn only — session stays alive
    STOP = "stop"  # the whole session is ending


class _SessionCredentialEnv:
    """Lazily resolves a task's required_credentials into shell env vars,
    memoised for a short TTL.

    A callable-backed cache rather than a one-shot dict so a vault
    unlocked *after* the session started still takes effect on the next
    shell call — but re-decrypting and re-auditing on literally every
    tool invocation would be wasteful and would spam the audit log, so
    resolution is only repeated after the TTL elapses.
    """

    _TTL = 30.0

    def __init__(self, vault: VaultStore, cred_ids: list[str], caller: str) -> None:
        self._vault = vault
        self._cred_ids = cred_ids
        self._caller = caller
        self._env: dict[str, str] = {}
        self._resolved_at = 0.0

    def resolve(self) -> tuple[dict[str, str], list[str]]:
        """Force a fresh resolution now. Called once eagerly at session
        start (so the system prompt can mention unavailable credentials
        from the first turn) and again by get_env() once the TTL lapses."""
        self._env, problems = self._vault.resolve_env(self._cred_ids, caller=self._caller)
        self._resolved_at = time.time()
        return self._env, problems

    def get_env(self) -> dict[str, str]:
        if time.time() - self._resolved_at > self._TTL:
            self.resolve()
        return self._env


# ── Strands imports ──────────────────────────────────────────────────────────

try:
    from strands import Agent
    HAS_STRANDS = True
except ImportError:
    HAS_STRANDS = False


# ── session ──────────────────────────────────────────────────────────────────


@dataclass
class Session:
    """A running agent session wrapping a Strands Agent."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    # Human-readable display name ("sleepy-panda") — generated in
    # SessionManager.start() rather than via a bare default_factory here
    # since it needs to check uniqueness against currently-active
    # sessions, which this dataclass has no access to on its own.
    name: str = ""
    mode: str = "agent"
    task_id: str | None = None
    project_id: str | None = None
    working_dir: str | None = None
    tokens_used: int = 0
    cost_usd: float = 0.0
    stop_reason: str = ""
    request_usage: dict[str, Any] = field(default_factory=dict)
    model: str = ""
    # The provider profile this session's model came from ("primary"
    # when no profiles are saved). Display only.
    provider_name: str = ""
    started_at: float = field(default_factory=time.time)
    # The prompt the session was started with (stored in its snapshot).
    opening_prompt: str = ""

    # Git branch this session works on. None = no branch (not a repo, no
    # working dir, advisory session, or git refused — see
    # SessionManager._ensure_branch). branch_created distinguishes "we
    # made this" from "it already existed and we checked it out", which
    # is what stop() keys its cleanup off: we only ever delete branches
    # we created ourselves.
    branch: str | None = None
    branch_created: bool = False
    branch_base: str = ""
    # True when start() made this session's git worktree (working_dir).
    # Teardown only ever removes worktrees it created, and only if empty.
    worktree_created: bool = False
    # Advisory sessions are read-only observers sharing another session's
    # working tree (a reviewer role on the same task). They never create
    # or switch branches — the writer owns HEAD — and never take over the
    # task's assigned_to.
    advisory: bool = False
    _tree_writer: bool = field(default=False, repr=False)
    # None = no allowlist, tool access follows mode as before. A set
    # restricts tool calls to exactly those names (plus
    # ALWAYS_ALLOWED_WITH_ALLOWLIST) regardless of mode — see
    # ModeInterventionHandler. Set on advisory sessions from Role.tools.
    allowed_tools: set[str] | None = None
    # Key of the Role (Workflows screen) that auto-fired this session,
    # if any — "" for a manually-started session. Display-only.
    role: str = ""
    # "inprocess" or "container"
    runtime_type: str = "inprocess"
    # Live ContainerHandle when running with container runtime; None otherwise.
    _container: Any = field(default=None, repr=False)
    # The session that spawned this one (delegation), if any.
    parent_id: str | None = None

    # Internal — not serialised. Multiple SSE subscribers (e.g. two browser
    # tabs open on the same agent) each get their own queue rather than
    # racing on one — see Session.subscribe()/unsubscribe(). _history is a
    # bounded ring buffer replayed to new subscribers so a viewer opening
    # the stream late still sees prior events (and is the seed for a
    # future replay scrubber).
    #
    # 500 was too small in practice: a single tool call is re-broadcast
    # on every incremental chunk as its args stream in (confirmed live —
    # one log_progress call alone produced 50+ raw events), so a real
    # session with a handful of tool calls blows past 500 within a turn
    # or two. The oldest events then silently fall off the ring buffer,
    # which looked like "navigate away and back and the earlier part of
    # the conversation is just gone" even though nothing was actually
    # broken in the replay path itself. 20000 is generous enough that no
    # realistic session hits it, while still bounding worst-case memory
    # for a truly runaway agent.
    _subscribers: list[asyncio.Queue[Event]] = field(default_factory=list, repr=False)
    _history: list[Event] = field(default_factory=list, repr=False)
    _history_limit: int = field(default=20000, repr=False)
    _agent: Any = field(default=None, repr=False)       # strands.Agent
    _task: asyncio.Task[Any] | None = field(default=None, repr=False)
    # Set by cancel() — tells _run_agent's cancellation handler whether to
    # report this as an interrupted turn (STATE_CHANGE, composer stays
    # usable, a follow-up send() can start a new turn) or the session
    # actually ending (ENDED).
    _cancel_kind: CancelKind = field(default=CancelKind.NONE, repr=False)
    _cancel_signal: threading.Event = field(default_factory=threading.Event, repr=False)
    # PIDs of background=true shell commands (dev servers, watchers) this
    # session's agent has started — these deliberately outlive any single
    # turn/interrupt, but SessionManager.stop() kills them so they don't
    # outlive the session itself forever.
    _background_pids: list[int] = field(default_factory=list, repr=False)
    # System-prompt components stored so set_mode() can rebuild the prompt
    # when autonomous is toggled — otherwise the agent keeps the original
    # mode's instruction forever, even after mode changes.
    _base_prompt: str = field(default="", repr=False)
    _task_context: str = field(default="", repr=False)
    _workspace_context: str = field(default="", repr=False)
    # The task's earlier progress, captured at start (and on a mode
    # change) rather than every turn, so the prompt stays stable.
    _previous_context: str = field(default="", repr=False)
    # Things start() tells the agent, e.g. credentials it couldn't unlock.
    _prompt_notes: list[str] = field(default_factory=list, repr=False)
    # Pending ask_user question — a dict with keys: event (threading.Event),
    # answer (str), question (str), options (list[str] | None). The tool
    # blocks on the Event; the /api/agent/{id}/answer endpoint sets it.
    _pending_question: dict | None = field(default=None, repr=False)
    # Last turn's error message, if it ended in an exception. Surfaced via
    # _agent_to_response so the UI can show a red indicator on an errored
    # (but still alive) session. Cleared at the start of the next turn — a
    # successful send() is a fresh start, not a continuation of the error.
    _last_error: str = field(default="", repr=False)
    # Called with every broadcast event so it can be persisted (see
    # session/persist.py). Set by SessionManager; None in bare tests.
    _on_event: Callable[[Event], None] | None = field(default=None, repr=False)
    # Messages that arrived while a turn was running (a subagent's
    # result, a parent's instructions). Delivered as the next turn when
    # the current one ends, so a session never runs two turns at once.
    _inbox: list[tuple[str, str]] = field(default_factory=list, repr=False)  # (message, source)
    _inbox_invocation_contexts: list[Any] = field(default_factory=list, repr=False)
    _last_invocation_context: Any = field(default=None, repr=False)
    # A subagent posts its result to its parent at the end of each turn,
    # unless the parent is blocking on it (spawn_agent wait=true).
    _report_to_parent: bool = field(default=True, repr=False)
    _writer_turn_active: bool = field(default=False, repr=False)
    # Sends that have been requested but haven't created their turn yet.
    # Counted as "running" so a message arriving in that gap queues
    # instead of starting a second turn alongside (send() yields before
    # it creates the task). _send_lock serializes the sends themselves.
    _starting: int = field(default=0, repr=False)
    _send_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    @property
    def running(self) -> bool:
        return self._starting > 0 or (self._task is not None and not self._task.done())

    def subscribe(self) -> asyncio.Queue[Event]:
        """Register a new SSE subscriber, pre-seeded with recent history."""
        q: asyncio.Queue[Event] = asyncio.Queue()
        for event in self._history:
            q.put_nowait(event)
        self._subscribers.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[Event]) -> None:
        """Remove a subscriber queue (e.g. on SSE client disconnect)."""
        if q in self._subscribers:
            self._subscribers.remove(q)

    def _broadcast(self, event: Event) -> None:
        """Push an event to history and every live subscriber."""
        self._history.append(event)
        if len(self._history) > self._history_limit:
            self._history = self._history[-self._history_limit:]
        for q in self._subscribers:
            q.put_nowait(event)
        if self._on_event is not None:
            try:
                self._on_event(event)
            except Exception:
                pass

    async def cancel(self, *, end_session: bool = True) -> None:
        """Cancel the running agent task.

        end_session=False is used by SessionManager.interrupt() — the
        current turn is cancelled but the session itself stays alive
        (see CancelKind.INTERRUPT).
        """
        self._cancel_kind = CancelKind.STOP if end_session else CancelKind.INTERRUPT
        self._cancel_signal.set()
        pending = self._pending_question
        if pending is not None:
            pending["cancelled"] = True
            event = pending.get("event")
            if event is not None:
                event.set()
        if self._agent is not None and hasattr(self._agent, "cancel"):
            try:
                self._agent.cancel(cancel_background_tasks=end_session)
            except Exception:
                pass
        if self._task is not None and not self._task.done():
            try:
                await asyncio.wait_for(
                    asyncio.shield(self._task), CANCEL_GRACE_SECONDS,
                )
            except TimeoutError:
                self._task.cancel()
            except asyncio.CancelledError:
                self._task.cancel()
                raise
            try:
                await self._task
            except asyncio.CancelledError:
                pass


# ── session manager ──────────────────────────────────────────────────────────


class SessionManager:
    """Creates, tracks, and tears down Strands-powered agent sessions."""

    def __init__(
        self,
        sessions_dir: Path,
        vault: VaultStore | None = None,
        *,
        persist: bool = True,
    ) -> None:
        self.sessions_dir = Path(sessions_dir)
        self.vault = vault
        self._sessions: dict[str, Session] = {}
        # Sessions and their transcripts are written to state.db as they
        # run (session/persist.py) so they survive restarts. persist=False
        # keeps a manager purely in memory.
        self._persist = persist
        # Held while a branch name is chosen and its worktree created.
        self._branch_lock = asyncio.Lock()
        # repo path -> session id of the writer that owns HEAD there.
        # git checkout is process-global, so two writer sessions in one
        # repo would fight over the working tree; the second one skips
        # branching rather than yanking files out from under the first.
        # This is the tradeoff worktrees would remove — see roadmap.md.
        self._repo_writers: dict[str, str] = {}

    @property
    def active(self) -> list[Session]:
        return list(self._sessions.values())

    def get(self, session_id: str) -> Session | None:
        return self._sessions.get(session_id)

    async def start(
        self,
        *,
        model: str = "",
        api_key: str = "",
        base_url: str | None = None,
        system_prompt: str = "",
        task_description: str | None = None,
        working_dir: str | None = None,
        mode: str = "agent",
        task_id: str | None = None,
        project_id: str | None = None,
        tools: list[Any] | None = None,
        runtime_override: str = "",
        advisory: bool = False,
        allowed_tools: list[str] | None = None,
        role: str = "",
        parent_id: str | None = None,
        resume_id: str | None = None,
        resume_name: str = "",
        resume_messages: list[Any] | None = None,
        resume_history: list[dict[str, Any]] | None = None,
        resume_started_at: float | None = None,
        provider: str = "",
        invocation_context: Any = None,
    ) -> Session:
        """Start a new Strands-powered agent session.

        Args:
            model: Model identifier. Empty = resolve from env/settings.
            api_key: API key. Empty = resolve from env/settings.
            base_url: Optional custom API base URL (MiniMax, local LLMs, etc.).
            system_prompt: System prompt for the agent (appended to task context).
            task_description: Initial task/message to send.
            working_dir: Working directory to bind into the sandbox.
            mode: Agent mode (agent, assistant, reviewer, security).
            task_id: Optional task ID. If set, task details are included in
                     the system prompt so the agent knows what to work on.
            project_id: Optional project ID reference.
            tools: Optional list of Strands tools. Task tools are always included.
            advisory: Read-only observer sharing another session's working
                      tree. Skips branch creation and does not claim the
                      task's assigned_to.
            allowed_tools: If given, restricts tool calls to exactly these
                      names (see ModeInterventionHandler) regardless of
                      mode. Typically a Role's tools list for an
                      advisory session; None elsewhere.
            role: Key of the Role that's auto-firing this session, if
                      any — display-only. "lead" marks a lead (session/lead.py).
            parent_id: The session that spawned this one, if any.
            resume_*: Bring a previous session back to life (a dormant
                      lead): same id and name, its saved agent conversation,
                      and its stored transcript for the UI.

        Returns:
            The created Session.
        """
        if not HAS_STRANDS:
            raise RuntimeError(
                "Strands SDK is not installed. "
                "Install with: pip install strands-agents"
            )

        # Resolve provider config. Tiered: explicit args (CLI) > role
        # override > workspace override > global default > env vars.
        # The role/workspace tiers look up a named provider profile and
        # feed its model/key/url as the "explicit" tier so they outrank
        # the global default. Env vars still win over everything (they
        # are handled inside resolve_provider itself).
        from agent_knots.provider import resolve_provider

        provider_name = ""
        if provider and not model and not api_key and not base_url:
            # A provider profile picked by name (a plan's per-task choice).
            from agent_knots.provider import resolve_provider_profile

            cfg = resolve_provider_profile(provider)
            if cfg is None:
                raise RuntimeError(f"No provider named {provider!r}. See Settings → Models.")
            model, api_key, base_url = cfg.model, cfg.api_key, cfg.base_url
            provider_name = provider
        elif not model and not api_key and not base_url:
            provider_name = self._provider_name_for_session(role, project_id)
        if not model and not api_key and not base_url:
            # No explicit override — check role then workspace for a
            # named provider profile.
            resolved = self._resolve_provider_for_session(role, project_id)
            if resolved:
                model, api_key, base_url = resolved

        provider = resolve_provider(model=model, api_key=api_key, base_url=base_url)
        if provider_name and not resume_id:
            swap = await self._apply_offline_policy(provider_name)
            if swap:
                provider_name, provider = swap
        if not provider.is_configured:
            raise RuntimeError(
                "No API key configured. Set one via:\n"
                "  export AGENT_KNOTS_API_KEY=<your-key>\n"
                "  export AGENT_KNOTS_MODEL=<model-id>\n"
                "Or configure a provider in the Settings screen."
            )

        session_id = resume_id or uuid.uuid4().hex[:12]
        from agent_knots.names import generate_name
        if resume_name:
            session_name = resume_name
        elif role == "lead":
            session_name = f"lead-{project_id}" if project_id else "lead"
        else:
            session_name = generate_name({s.name for s in self._sessions.values()})

        from agent_knots import runs

        run_settings = runs.load()
        model_instance = None
        if run_settings.failover_provider:
            model_instance, run_settings = await self._build_session_model(provider, session_id)

        task_context = self._resolve_task_context(session_id, task_id, advisory)
        workspace_context = self._build_workspace_context(project_id)
        previous_context = _previous_context(task_id)
        resolved_working_dir = self._resolve_working_dir(working_dir, project_id, session_id)

        # Branch before anything binds to the working tree — the sandbox
        # and the shell/editor tools below all take resolved_working_dir
        # as their cwd, and checking out afterwards would swap files
        # underneath an agent that had already started.
        branch_result = await self._ensure_branch(
            resolved_working_dir, project_id, task_id, session_id, advisory,
            session_name=session_name, prompt=task_description or "",
        )
        # Writers get their own worktree; advisory sessions get the
        # writer's. Either way the session works there, never in the
        # user's own checkout.
        if branch_result.worktree:
            resolved_working_dir = branch_result.worktree
        elif (
            not advisory and not branch_result.name and resolved_working_dir
            and is_repo(Path(resolved_working_dir))
        ):
            # Neither a worktree nor a branch of its own: starting anyway
            # would put a writer straight into the user's checkout.
            raise RuntimeError(
                "Couldn't give this agent its own branch "
                f"({branch_result.skipped_reason}), so it wasn't started in your checkout."
            )

        # Resolved once, synchronously, so any unavailable credential is
        # visible in the system prompt from the agent's first turn
        # rather than only surfacing when a shell command using it first
        # fails. cred_env (if any) is then handed to the shell tool below
        # as a re-resolving provider, so unlocking the vault later still
        # takes effect on the next command.
        cred_env, cred_problems = self._resolve_credential_env(task_id, session_id)
        prompt_notes = ["Unavailable credentials: " + "; ".join(cred_problems)] if cred_problems else []
        where = _working_dir_note(resolved_working_dir, project_id, branch_result.name, advisory)
        if where:
            prompt_notes.append(where)

        runtime_type = self._resolve_runtime_type(runtime_override, project_id)
        container_handle = None
        if (
            runtime_type == "container"
            and not advisory
            and role != "lead"
            and resolved_working_dir
        ):
            from agent_knots.container.config import resolve_container_spec
            from agent_knots.container.engine import start_session_container
            from agent_knots.storage import project_store, task_store

            proj_obj = project_store().get(project_id) if project_id else None
            task_obj = task_store().get(task_id) if task_id else None
            spec = resolve_container_spec(
                project=proj_obj,
                task=task_obj,
                working_dir=resolved_working_dir,
            )
            container_handle = await start_session_container(
                session_id, resolved_working_dir, spec,
            )
            net_note = {
                "isolated": "isolated (no outbound internet; localhost preview forwarding works)",
                "bridge": "online (bridge)",
                "none": "air-gapped (no network)",
            }.get(container_handle.network_mode, container_handle.network_mode)
            prompt_notes.append(
                f"Container sandbox: shell and custom tools run inside an isolated "
                f"{container_handle.engine} container (image {container_handle.image}, "
                f"network: {net_note}) with the workspace mounted at /workspace. "
                "When starting a dev server for preview, bind it to 0.0.0.0 (not 127.0.0.1) "
                "so the cockpit's localhost preview forwarder can reach it."
            )

        try:
            # Built here, after the branch step, so the repo's AGENTS.md is
            # read from the worktree the agent will actually work in.
            # Memories matching the task (or the session's own prompt) become
            # its start hints. Off the event loop: it may call the embedder.
            # Knowledge base hints the same way, from the knowledge bases
            # attached to this workspace and role.
            from agent_knots.knowledge import hints as kb_hints
            from agent_knots.prompts import PromptContext, build_prompt

            kb_role = role
            kb_hints.register(session_id, project_id, kb_role)
            if not resume_id:
                from agent_knots.memory.hints import prepare_start

                hint_query = _hint_query(task_id) or task_description or system_prompt
                await asyncio.to_thread(prepare_start, session_id, hint_query, project_id)
                await asyncio.to_thread(kb_hints.prepare_start, session_id, hint_query, project_id,
                                        kb_role)

            full_prompt = build_prompt(PromptContext(
                role=role, session_id=session_id, mode=mode, project_id=project_id,
                working_dir=resolved_working_dir,
                session_prompt=system_prompt, workspace_context=workspace_context,
                task_context=task_context, previous_context=previous_context, notes=prompt_notes,
            ))

            # Custom (shell-command) tools are bound to resolved_working_dir here
            # since, unlike the built-in shell/editor tools below, they have no
            # separate sandboxed-swap step.
            cancel_signal = threading.Event()
            all_tools = self._build_tools(
                tools, resolved_working_dir, session_id, project_id, is_child=bool(parent_id),
                role=kb_role, cancel_signal_provider=lambda: cancel_signal,
                container=container_handle,
            )
            if role == "lead":
                from agent_knots.session.lead import child_worktree, make_lead_tools

                all_tools.extend(make_lead_tools(
                    resolved_working_dir, lambda agent: child_worktree(self, session_id, agent),
                ))
                from agent_knots.session.features import make_propose_plan_tool

                all_tools.append(make_propose_plan_tool(self, session_id))
            elif advisory:
                # A reviewer shares the writer's tree read-only: it can't use
                # the editor or shell, so give it read-only ways to see the work.
                from agent_knots.session.lead import list_workspaces, make_repo_read_tools

                all_tools.extend(make_repo_read_tools(resolved_working_dir))
                if allowed_tools and "list_workspaces" in allowed_tools:
                    all_tools.append(list_workspaces)
                if resolved_working_dir and allowed_tools and "run_check" in allowed_tools:
                    # ...and a way to run the tests there: run_check puts back
                    # anything the command changes (review_checks.py).
                    from agent_knots.review_checks import make_run_check_tool

                    wd = str(resolved_working_dir)
                    all_tools.append(make_run_check_tool(
                        wd, session_id,
                        writer_busy=lambda: self._writer_busy(wd, session_id),
                        cancel_signal_provider=lambda: cancel_signal,
                    ))
            # The model's context size, which late compaction measures against
            # (Settings → Models, else what its server reports, else the
            # default). Off the event loop: it may ask the server.
            if model_instance is None:
                model_instance, run_settings = await self._build_session_model(provider, session_id)

            # background_pids is created here (before the Session below exists)
            # and handed to both the shell tool closure and the Session itself
            # as the same list object, so a background=true shell command's pid
            # lands somewhere SessionManager.stop() can find and clean up later
            # — without this, a dev server an agent starts in the background
            # would outlive the session indefinitely.
            ws_sandbox, background_pids = self._maybe_create_sandbox(resolved_working_dir)
            all_tools = self._swap_sandboxed_tools(
                all_tools, ws_sandbox, session_id, background_pids,
                env_provider=cred_env.get_env if cred_env else None,
                cancel_signal_provider=lambda: cancel_signal,
                container=container_handle,
            )
            # Only the tools this session may call: a definition it can't use
            # is still sent (and paid for) on every model call.
            from agent_knots.session.context import make_conversation_manager, trim_tools

            all_tools = trim_tools(
                all_tools, allowed=set(allowed_tools) if allowed_tools is not None else None,
                is_child=bool(parent_id),
            )
            archive_dir = None
            if run_settings.context_offload:
                from agent_knots.session.context_spike import archive_dir_for

                archive_dir = archive_dir_for(session_id)
            conversation_manager = make_conversation_manager(
                None, provider, archive_dir=archive_dir, settings=run_settings,
            )

            # Create the agent with mode-aware intervention handler.
            from agent_knots.intervention import ModeInterventionHandler

            intervention_handler = ModeInterventionHandler(
                get_mode=lambda: session.mode,
                get_allowed_tools=lambda: session.allowed_tools,
            )

            agent_options: dict[str, Any] = {
                "model": model_instance,
                "messages": resume_messages or None,
                "tools": all_tools,
                "system_prompt": full_prompt,
                "sandbox": None,
                "agent_id": session_id,
                "interventions": [intervention_handler],
                "retry_strategy": self._make_retry_strategy(session_id),
            }
            if run_settings.context_offload:
                agent_options["context_manager"] = conversation_manager
            else:
                agent_options["conversation_manager"] = conversation_manager
            agent = Agent(**agent_options)
        except Exception:
            if container_handle is not None:
                await container_handle.stop()
            raise

        session = Session(
            id=session_id,
            name=session_name,
            mode=mode,
            task_id=task_id,
            project_id=project_id,
            working_dir=resolved_working_dir,
            model=provider.model,
            provider_name=provider_name,
            branch=branch_result.name,
            branch_created=branch_result.created,
            worktree_created=branch_result.worktree_created,
            branch_base=branch_result.base,
            advisory=advisory,
            _tree_writer=(
                not advisory and resolved_working_dir is not None
                and any(
                    getattr(t, "tool_name", "") in {"editor", "shell", "editor_tool", "shell_tool"}
                    for t in all_tools
                )
            ),
            allowed_tools=set(allowed_tools) if allowed_tools is not None else None,
            role=role,
            runtime_type="container" if container_handle is not None else "inprocess",
            _container=container_handle,
            parent_id=parent_id,
            started_at=resume_started_at or time.time(),
            opening_prompt=task_description or "",
            _agent=agent,
            _cancel_signal=cancel_signal,
            _background_pids=background_pids,
            _base_prompt=system_prompt,
            _task_context=task_context,
            _workspace_context=workspace_context,
            _previous_context=previous_context,
            _prompt_notes=prompt_notes,
        )
        self._sessions[session_id] = session
        if resume_history:
            from agent_knots.events import event_from_dict

            # Already stored: show it, don't record it again.
            restored = [event_from_dict(d) for d in resume_history]
            session._history = restored[-session._history_limit:]
            self._attach_recorder(session, record_existing=False)
        else:
            self._attach_recorder(session)

        if branch_result.name and resolved_working_dir and not advisory:
            self._repo_writers[resolved_working_dir] = session_id
        if role != "lead":  # a lead never branches; nothing to announce
            self._announce_branch(session, branch_result)
        self._announce_credential_problems(session, cred_problems)

        if not run_settings.context_offload:
            conversation_manager._session = session
        self._register_hooks(agent, session, task_id)

        # A session started with no explicit prompt but a bound task still
        # needs its first turn kicked off — the task's full context is
        # already in full_prompt above, but both runtimes only start the
        # agent when task_description is non-empty, so an "agent" mode
        # session attached to a task via a bare "Start" button (prompt
        # always "") would otherwise sit idle forever, looking dead until
        # something else (e.g. assume/relinquish + a typed message)
        # happened to trigger a turn.
        initial_message = task_description or ("Begin working on the assigned task." if task_id else "")

        from agent_knots.session.runtime import create_runtime
        runtime = create_runtime(self, runtime_type=runtime_type)
        await runtime.start(session, {
            "model": provider.model,
            "api_key": provider.api_key,
            "base_url": provider.base_url or "",
            "workspace_dir": resolved_working_dir or "",
            "system_prompt": full_prompt,
            "task_description": initial_message,
            "invocation_context": invocation_context,
        })

        return session

    async def stop(self, session_id: str) -> None:
        """Stop a running session."""
        session = self._sessions.pop(session_id, None)
        if session is None:
            return
        await session.cancel()
        from agent_knots.knowledge.hints import forget as kb_forget
        from agent_knots.memory.hints import forget

        forget(session_id)
        kb_forget(session_id)

        # Background=true commands (dev servers, watchers) are meant to
        # outlive any single turn, but not the session itself — clean
        # them up now or they'd leak forever once the session is gone.
        if session._background_pids:
            from agent_knots.sandbox_tools import kill_background_process
            for pid in session._background_pids:
                kill_background_process(pid)

        if session._container is not None:
            await session._container.stop()
            session._container = None

        await self._teardown_branch(session)
        self._record_wastebin(session)

        session._broadcast(Event(
            type=EventType.ENDED,
            session_id=session_id,
            message="Session stopped.",
        ))

        if session.tokens_used > 0:
            from agent_knots.usage import UsageEntry, record

            record(UsageEntry(
                session_id=session.id,
                model=session.model,
                task_id=session.task_id,
                tokens=session.tokens_used,
                cost_usd=session.cost_usd,
            ))

        recorder = self._recorder()
        if recorder is not None:
            from agent_knots.session.persist import ENDED

            recorder.record_snapshot(
                session.id, self._session_meta(session), state=ENDED, ended_at=time.time(),
            )
            recorder.flush()

    async def park(self, session_id: str) -> bool:
        """Shelve a live lead session as DORMANT so the user can start or
        switch to another conversation and resume this one later with its
        full transcript and model conversation intact.

        Unlike stop(), this does not broadcast ENDED or write a wastebin
        tombstone. Returns True if a live session was parked.
        """
        session = self._sessions.pop(session_id, None)
        if session is None:
            return False
        await session.cancel(end_session=False)
        from agent_knots.knowledge.hints import forget as kb_forget
        from agent_knots.memory.hints import forget

        forget(session_id)
        kb_forget(session_id)

        self._snapshot(session)
        recorder = self._recorder()
        if recorder is not None:
            from agent_knots.session.persist import DORMANT

            recorder.record_snapshot(
                session.id, self._session_meta(session), state=DORMANT,
            )
            recorder.flush()
        return True

    def _record_wastebin(self, session: Session) -> None:
        """Leave a tombstone for this session — otherwise stop() is the
        last anyone ever hears of it: sessions aren't persisted, so
        without this there'd be no history and no way to find (let
        alone clean up) whatever branch or workdir it left behind.

        Every session gets one, even a completely trivial one with no
        branch and nothing written — that's what makes this double as
        session history, not just a cleanup queue. Never lets bookkeeping
        block a session from actually stopping.
        """
        try:
            from agent_knots.config import session_workdir
            from agent_knots.storage import task_store, wastebin_store
            from agent_knots.wastebin import WastebinEntry

            task_title = ""
            if session.task_id:
                task = task_store().get(session.task_id)
                if task:
                    task_title = task.title

            is_auto_workdir = bool(
                session.working_dir
                and session.working_dir == str(session_workdir(session.id)),
            )

            from agent_knots.events import serialize_event

            wastebin_store().add(
                WastebinEntry(
                    session_id=session.id,
                    name=session.name,
                    task_id=session.task_id,
                    task_title=task_title,
                    project_id=session.project_id,
                    branch=session.branch,
                    branch_base=session.branch_base,
                    working_dir=session.working_dir or "",
                    is_auto_workdir=is_auto_workdir,
                    role=session.role,
                    advisory=session.advisory,
                    mode=session.mode,
                    model=session.model,
                    tokens_used=session.tokens_used,
                    cost_usd=session.cost_usd,
                    started_at=session.started_at,
                ),
                # With persistence on, the transcript is already in the
                # session_events table; only fall back to the JSON file
                # for a purely in-memory manager.
                history=None if self._recorder() is not None
                else [serialize_event(e) for e in session._history],
            )
        except Exception:
            pass

    # ── persistence ──────────────────────────────────────────────────────

    def _recorder(self) -> Any:
        """The shared SessionRecorder, or None when persistence is off or
        unavailable. Never raises."""
        if not self._persist:
            return None
        try:
            from agent_knots.storage import session_recorder

            return session_recorder()
        except Exception:
            return None

    @staticmethod
    def _session_meta(session: Session) -> dict[str, Any]:
        """Metadata snapshot stored in the sessions table: enough to
        rebuild a wastebin entry if this process dies mid-session."""
        import os

        from agent_knots.config import session_workdir

        return {
            "id": session.id,
            "name": session.name,
            "parent_id": session.parent_id,
            "task_id": session.task_id,
            "project_id": session.project_id,
            "mode": session.mode,
            "model": session.model,
            "role": session.role,
            "advisory": session.advisory,
            "branch": session.branch,
            "branch_base": session.branch_base,
            "working_dir": session.working_dir or "",
            "is_auto_workdir": bool(
                session.working_dir and session.working_dir == str(session_workdir(session.id)),
            ),
            "tokens_used": session.tokens_used,
            "started_at": session.started_at,
            # The prompt it was started with has no event of its own; the
            # memory curator reads it from here.
            "prompt": session.opening_prompt,
            "pid": os.getpid(),
        }

    def _attach_recorder(self, session: Session, *, record_existing: bool = True) -> None:
        """Start persisting a session: snapshot now, then record every
        event it broadcasts (and, unless resuming, any already in its
        history)."""
        recorder = self._recorder()
        if recorder is None:
            return
        from agent_knots.events import serialize_event

        recorder.record_snapshot(session.id, self._session_meta(session))
        if record_existing:
            for event in session._history:
                recorder.record_event(session.id, serialize_event(event))
        session._on_event = lambda e, sid=session.id: recorder.record_event(sid, serialize_event(e))

    def _snapshot(self, session: Session) -> None:
        """Refresh a live session's stored metadata (tokens, branch...)."""
        if session.id not in self._sessions:
            return
        recorder = self._recorder()
        if recorder is not None:
            recorder.record_snapshot(session.id, self._session_meta(session))
            agent = session._agent
            messages = getattr(agent, "messages", None) if agent is not None else None
            if isinstance(messages, list):
                recorder.record_messages(session.id, messages)

    async def _teardown_branch(self, session: Session) -> None:
        """Release the session's hold on the repo, deleting its branch
        only if the session left nothing behind.

        A branch with commits is always kept — that's the work. An empty
        one is noise from a session that started and did nothing, so it
        goes. Never raises: teardown failing must not stop a session
        being stopped.
        """
        if session.working_dir:
            if self._repo_writers.get(session.working_dir) == session.id:
                del self._repo_writers[session.working_dir]

        owns_worktree = session.worktree_created and session.working_dir
        if owns_worktree and session.branch and session.branch_base:
            try:
                removed = await remove_worktree_if_empty_async(
                    Path(session.working_dir), session.branch, session.branch_base,
                    delete_branch=session.branch_created,
                )
                if removed:
                    message = (
                        f"Removed empty branch {session.branch}." if session.branch_created
                        else "Removed its empty worktree."
                    )
                    if session.branch_created:
                        session.branch = None
                    session._broadcast(Event(
                        type=EventType.STATE_CHANGE,
                        session_id=session.id,
                        message=message,
                        data={"branch": session.branch},
                    ))
            except Exception:
                pass
            return

        if not (session.branch_created and session.working_dir and session.branch_base):
            return
        if is_linked_worktree(Path(session.working_dir)):
            return
        try:
            deleted = await delete_branch_if_empty_async(
                Path(session.working_dir), session.branch, session.branch_base,
            )
            if deleted:
                message = f"Removed empty branch {session.branch}."
                # Reflect reality on the Session object itself, not just
                # the broadcast event — anything reading session.branch
                # after teardown (e.g. the wastebin tombstone written
                # right after this) must see that it's gone, not a name
                # that no longer exists on disk.
                session.branch = None
                session._broadcast(Event(
                    type=EventType.STATE_CHANGE,
                    session_id=session.id,
                    message=message,
                    data={"branch": None},
                ))
        except Exception:
            pass

    async def send(
        self, session_id: str, message: str, *, source: str = "user", reserved: bool = False,
        invocation_context: Any = None,
    ) -> None:
        """Send a follow-up message to an agent session.

        Awaits completion of any in-progress turn before starting a new one.
        source says who it's from ("user", "subagent", "parent", "inbox"),
        so the UI can tell your messages from ones agents sent each other.
        """
        session = self._sessions.get(session_id)
        if session is None:
            raise ValueError(f"session {session_id!r} not found")
        if session._agent is None:
            raise RuntimeError("agent not initialised")

        # Count this send as busy from now (unless the caller already
        # reserved it), so deliver() queues anything arriving meanwhile.
        if not reserved:
            session._starting += 1
        try:
            async with session._send_lock:
                # Wait for the previous turn to finish. Never cancel it:
                # this used wait_for(timeout=30), which cancels on timeout,
                # so a message to an agent busy for more than 30s (any slow
                # local model) silently killed its turn. Callers that
                # shouldn't block use deliver(), which queues instead.
                if session._task is not None and not session._task.done():
                    await asyncio.wait([session._task])

                # Yield to let the event loop process the task's final cleanup.
                await asyncio.sleep(0)

                # If this session's container was suspended while paused in Review,
                # recreate it transparently before the next turn executes tools.
                if session._container is not None and getattr(session._container, "_suspended", False):
                    await session._container.ensure_running()

                session._broadcast(Event(
                    type=EventType.USER,
                    session_id=session_id,
                    message=message,
                    data=None if source == "user" else {"source": source},
                ))

                # New memory hints for this message go on the agent's copy
                # of it, not into the prompt.
                agent_message = await self._with_memory_hints(session, message)

                # A new turn is a fresh start — drop any error from the previous
                # turn so the UI's indicator doesn't stay red once work resumes.
                session._last_error = ""

                # Pick up prompt edits (Settings → Prompts, workspace
                # instructions, AGENTS.md) made since the last turn.
                self.refresh_prompt(session)

                session._cancel_signal.clear()
                kwargs = (
                    {"invocation_context": invocation_context}
                    if invocation_context is not None else {}
                )
                session._task = asyncio.create_task(
                    self._run_agent(session, session._agent, agent_message, **kwargs)
                )
        finally:
            session._starting -= 1

    async def _with_memory_hints(self, session: Session, message: str) -> str:
        """message plus a note of memories that match it and this session
        hasn't seen. Gives up quietly after a few seconds: memory must
        never hold up a turn."""
        from agent_knots.knowledge import hints as kb_hints
        from agent_knots.memory.hints import for_message, message_note

        try:
            hits = await asyncio.wait_for(
                asyncio.to_thread(for_message, session.id, message, session.project_id), 5,
            )
        except Exception:
            hits = []
        try:
            docs = await asyncio.wait_for(
                asyncio.to_thread(kb_hints.for_message, session.id, message), 5,
            )
        except Exception:
            docs = []
        notes = []
        if hits:
            self.memory_event(session.id, "hints", [h.memory for h in hits])
            notes.append(message_note(hits))
        if docs:
            self.knowledge_event(session.id, docs)
            notes.append(kb_hints.message_note(docs))
        return "\n\n".join([message, *notes])

    def knowledge_event(self, session_id: str, hits: list[Any]) -> None:
        """Show the doc hints given with a message in the transcript."""
        session = self._sessions.get(session_id)
        if session is None or not hits:
            return
        items = [{"id": h.chunk.id, "heading": h.chunk.heading or h.document.title,
                  "kb": h.kb_name, "kb_id": h.chunk.kb_id} for h in hits]
        session._broadcast(Event(
            type=EventType.MEMORY, session_id=session_id,
            message=f"{len(items)} doc hint{'s' if len(items) != 1 else ''} for this message",
            data={"kind": "kb_hints", "outcome": "", "docs": items},
        ))

    def memory_event(
        self, session_id: str, kind: str, memories: list[Any], *, outcome: str = "",
    ) -> None:
        """Show memory activity in a transcript: kind "hints" (given with a
        message) or "saved" (the agent saved or matched one)."""
        session = self._sessions.get(session_id)
        if session is None or not memories:
            return
        items = [{"id": m.id, "hint": m.hint, "kind": m.kind, "evidence": m.evidence}
                 for m in memories]
        if kind == "saved":
            what = {"repeat": "Matched an existing memory", "updated": "Updated memory",
                    "exception": "Not saved, an exception to memory",
                    "conflict": "Saved to memory, in conflict with another",
                    "replaced": "Saved to memory, replacing an older one",
                    "per_workspace": "Saved to memory for this workspace",
                    "echo": "Repeated a memory it was shown (not counted as backing)",
                    "disputed": "Reported a memory as wrong"}.get(
                outcome, "Saved to memory")
            text = f"{what}: {memories[0].id}"
        else:
            text = f"{len(items)} memory hint{'s' if len(items) != 1 else ''} for this message"
        session._broadcast(Event(
            type=EventType.MEMORY, session_id=session_id, message=text,
            data={"kind": kind, "outcome": outcome, "memories": items},
        ))

    async def deliver(
        self, session_id: str, message: str, *, source: str, invocation_context: Any = None,
    ) -> str:
        """Hand a session a message from another agent: start a turn now
        if it's idle, otherwise queue it for when its current turn ends.
        Returns "sent", "queued" or "gone"."""
        session = self._sessions.get(session_id)
        if session is None:
            return "gone"
        if session.running:
            session._inbox.append((message, source))
            session._inbox_invocation_contexts.append(invocation_context)
            return "queued"
        kwargs = (
            {"invocation_context": invocation_context}
            if invocation_context is not None else {}
        )
        await self.send(session_id, message, source=source, **kwargs)
        return "sent"

    async def _report_to_parent(self, child: Session) -> None:
        """Post a finished subagent turn's result into its parent's
        conversation, so the parent never has to poll."""
        parent = self._sessions.get(child.parent_id or "")
        if parent is None:
            return
        from agent_knots.session.subagents import build_result, format_result

        try:
            result = await asyncio.to_thread(build_result, child)
        except Exception:
            return
        parent._broadcast(Event(
            type=EventType.DELEGATE,
            session_id=parent.id,
            message=f"{child.name}: {result.get('state')}",
            data={"kind": "result", "sub_session_id": child.id, **{
                k: result.get(k) for k in (
                    "name", "state", "title", "task_status", "branch",
                    "criteria_met", "criteria_total", "files_changed",
                )
            }},
        ))
        kwargs = (
            {"invocation_context": child._last_invocation_context}
            if child._last_invocation_context is not None else {}
        )
        await self.deliver(
            parent.id, format_result(result), source="subagent", **kwargs,
        )

    def _after_turn(self, session: Session) -> None:
        """Turn-end bookkeeping: report to the parent, then run anything
        that queued up while the turn was running."""
        if session.id not in self._sessions:
            return
        loop = asyncio.get_running_loop()
        if session.parent_id and session._report_to_parent:
            loop.create_task(self._report_to_parent(session))
        if session._inbox:
            # One sender at a time: the next run of messages from the same
            # source becomes the next turn; anything after it waits for
            # that turn to end. Keeps your messages from being merged into
            # (and shown as) an agent report, and vice versa.
            source = session._inbox[0][1]
            contexts = session._inbox_invocation_contexts
            invocation_context = contexts[0] if contexts else None
            group: list[str] = []
            while session._inbox and session._inbox[0][1] == source:
                group.append(session._inbox.pop(0)[0])
                if contexts:
                    contexts.pop(0)
            # Reserve now, synchronously: the send runs as a separate task,
            # and a message arriving before it starts must queue, not race.
            session._starting += 1
            text = "\n\n".join(group)
            kwargs = (
                {"invocation_context": invocation_context}
                if invocation_context is not None else {}
            )
            loop.create_task(self.send(
                session.id, text, source=source, reserved=True, **kwargs,
            ))

    async def interrupt(self, session_id: str) -> None:
        """Cancel the agent's current turn only.

        Unlike stop(), the session is not removed — it stays in
        self._sessions so a follow-up send() can pick the conversation
        back up. A no-op if the agent isn't currently running.
        """
        session = self._sessions.get(session_id)
        if session is None:
            raise ValueError(f"session {session_id!r} not found")
        if not session.running:
            return
        await session.cancel(end_session=False)

    async def set_mode(self, session_id: str, mode: str) -> None:
        """Change the agent's raw mode field.

        Tools run in every mode — 'reviewer'/'security' are the only ones
        an intervention handler denies tool calls in (see
        intervention.py). 'agent' vs 'assistant' doesn't gate tool
        permission at all; it's read by set_autonomous()/the web UI as
        "is this task-attached session currently self-directing or
        paused for conversation" — see set_autonomous() below, which is
        almost always what you want to call instead of this for that
        agent/assistant toggle, since it also handles interrupting the
        current turn and resuming the task.

        Also rebuilds the system prompt so the agent's own instructions
        match its current mode — without this the agent still thinks it's
        autonomous (or interactive) based on whatever mode the session
        was created in, regardless of later toggles.
        """
        session = self._sessions.get(session_id)
        if session is None:
            raise ValueError(f"session {session_id!r} not found")

        session.mode = mode

        # Rebuild the system prompt from stored components with the new mode.
        session._previous_context = _previous_context(session.task_id)
        self.refresh_prompt(session)

        session._broadcast(Event(
            type=EventType.STATE_CHANGE,
            session_id=session_id,
            message=f"Mode changed to {mode}",
        ))

    async def set_autonomous(self, session_id: str, on: bool) -> None:
        """Toggle a task-attached session between autonomous (self-
        directed from the task) and paused (interactive, back-and-forth
        — still fully tool-capable, just not self-continuing) work.

        Turning it off interrupts whatever's currently running
        immediately — the equivalent of "hold up" — and stops it from
        self-continuing until turned back on. Turning it back on nudges
        the agent to resume the task, incorporating anything discussed
        while paused. Sending a message while autonomous is still on is
        itself a "hold up": the web UI calls this with on=False before
        sending, rather than requiring an explicit toggle first.
        """
        session = self._sessions.get(session_id)
        if session is None:
            raise ValueError(f"session {session_id!r} not found")

        if on:
            await self.set_mode(session_id, "agent")
            if session.task_id:
                await self.deliver(
                    session_id,
                    "Resume working on the task — pick up where you left "
                    "off, taking into account anything discussed above.",
                    source="user",
                )
        else:
            await self.interrupt(session_id)
            await self.set_mode(session_id, "assistant")

    def checkpoint(self, session_id: str, label: str) -> None:
        """Mark a checkpoint in the thread. No real snapshot is taken —
        this only broadcasts a marker event for the UI's "revert to
        here" affordance. Real checkpoint/revert (conversation-history +
        worktree snapshotting) is real, larger, future work. A prior
        save_checkpoint/load_checkpoint implementation was removed as
        orphaned dead code rather than wired up.
        """
        session = self._sessions.get(session_id)
        if session is None:
            raise ValueError(f"session {session_id!r} not found")
        session._broadcast(Event(
            type=EventType.CHECKPOINT,
            session_id=session_id,
            message=label,
        ))

    def revert(self, session_id: str, label: str) -> None:
        """"Revert to" a checkpoint — logs the action, does not actually
        roll back any state. See checkpoint()'s docstring."""
        session = self._sessions.get(session_id)
        if session is None:
            raise ValueError(f"session {session_id!r} not found")
        session._broadcast(Event(
            type=EventType.STATE_CHANGE,
            session_id=session_id,
            message=f"Workspace reverted to checkpoint {label!r} (not implemented — no real snapshot exists yet).",
        ))

    # ── internals ─────────────────────────────────────────────────────────

    async def _run_agent(
        self,
        session: Session,
        agent: Agent,
        prompt: str,
        invocation_context: Any = None,
    ) -> None:
        if not session._tree_writer or not session.working_dir:
            await self._run_agent_turn(session, agent, prompt, invocation_context)
            return
        from agent_knots.review_checks import writer_tree_turn

        async with writer_tree_turn(session.working_dir):
            session._writer_turn_active = True
            try:
                await self._run_agent_turn(session, agent, prompt, invocation_context)
            finally:
                session._writer_turn_active = False

    async def _run_agent_turn(
        self,
        session: Session,
        agent: Agent,
        prompt: str,
        invocation_context: Any = None,
    ) -> None:
        """Run the agent with a prompt, broadcasting events to subscribers."""
        session.stop_reason = ""
        session.request_usage = {}
        session._last_invocation_context = invocation_context
        history_size = len(getattr(agent, "messages", []) or [])
        finished = False
        try:
            session._broadcast(Event(
                type=EventType.STATE_CHANGE,
                session_id=session.id,
                message="Agent started.",
            ))

            chunk_state: dict[str, Any] = {}
            from agent_knots import runs
            from agent_knots.usage import request_report

            stream_kwargs: dict[str, Any] = {"cancel_signal": session._cancel_signal}
            limits = runs.load().request_limits()
            if limits:
                stream_kwargs["limits"] = limits
            if invocation_context is not None:
                stream_kwargs["invocation_context"] = invocation_context

            async for chunk in agent.stream_async(prompt, **stream_kwargs):
                if session._cancel_kind is not CancelKind.NONE:
                    # Show nothing more, but let the SDK end the stream
                    # itself. Leaving it early closes the generator from
                    # another context, which logs a traceback on each Stop.
                    # cancel() forces the task if this takes too long.
                    continue

                if isinstance(chunk, dict) and "result" in chunk:
                    agent_result = chunk["result"]
                    session.stop_reason = str(getattr(agent_result, "stop_reason", "") or "")
                    context = getattr(agent_result, "invocation_context", None)
                    session._last_invocation_context = context
                    session.request_usage = request_report(context)

                result = self._chunk_to_event(session.id, chunk, chunk_state)
                if result is not None:
                    for event in (result if isinstance(result, list) else [result]):
                        session._broadcast(event)

            if (
                prompt
                and session.stop_reason.startswith("limit_")
                and len(getattr(agent, "messages", []) or []) == history_size
                and hasattr(agent, "_append_messages")
            ):
                await agent._append_messages(
                    {"role": "user", "content": [{"text": prompt}]},
                    invocation_context=session._last_invocation_context,
                )

            if session._cancel_kind is CancelKind.NONE:
                finished = True
                # A clean finish clears any prior error — the indicator
                # should go green/amber, not stay red from a previous
                # failed turn that's since recovered.
                session._last_error = ""
                # A turn finishing is NOT the session ending — send() can
                # still start another turn afterward (multi-turn chat).
                # EventType.ENDED is reserved for stop()/cancellation, so
                # the frontend's composer only locks into replay mode on
                # a real end, not after every response.
                if session.stop_reason.startswith("limit_"):
                    label = session.stop_reason.removeprefix("limit_").replace("_", " ")
                    session._broadcast(Event(
                        type=EventType.STATE_CHANGE,
                        session_id=session.id,
                        message=f"Run limit reached: {label}. Send another message to continue.",
                    ))
                else:
                    session._broadcast(Event(
                        type=EventType.STATE_CHANGE,
                        session_id=session.id,
                        message="Agent finished.",
                    ))
            elif session._cancel_kind is CancelKind.INTERRUPT:
                session._broadcast(Event(
                    type=EventType.STATE_CHANGE,
                    session_id=session.id,
                    message="Cancelled — send another message to continue.",
                ))
            else:
                session._broadcast(Event(
                    type=EventType.ENDED,
                    session_id=session.id,
                    message="Agent cancelled.",
                ))

        except asyncio.CancelledError:
            if not finished:
                if session._cancel_kind is CancelKind.INTERRUPT:
                    session._broadcast(Event(
                        type=EventType.STATE_CHANGE,
                        session_id=session.id,
                        message="Cancelled — send another message to continue.",
                    ))
                else:
                    session._broadcast(Event(
                        type=EventType.ENDED,
                        session_id=session.id,
                        message="Agent cancelled.",
                    ))
        except Exception as exc:
            session._last_error = str(exc)
            session._broadcast(Event(
                type=EventType.ERROR,
                session_id=session.id,
                error=str(exc),
                message=f"Agent error: {exc}",
            ))
        finally:
            session._cancel_kind = CancelKind.NONE
            self._snapshot(session)
            try:
                self._after_turn(session)
            except Exception:
                pass

    @staticmethod
    def _chunk_to_event(
        session_id: str, chunk: Any, _state: dict[str, Any] | None = None
    ) -> Event | list[Event] | None:
        """Translate a Strands stream chunk into an agent-knots Event (or,
        when a single delta straddles a <think>/</think> boundary, two).

        Uses _state dict to track accumulated text and avoid duplicates
        (Strands sends both incremental contentBlockDelta and accumulated
        data+delta for the same text).
        """
        if _state is None:
            _state = {}

        now = time.time()

        if not isinstance(chunk, dict):
            return None

        # Lifecycle bookmarks — skip.
        if any(k in chunk for k in ('init_event_loop', 'start', 'start_event_loop',
                                       'force_stop', 'force_stop_reason')):
            return None

        # Reasoning sent the standard way (OpenAI-compatible
        # `reasoning_content`, e.g. Qwen on llama.cpp): Strands surfaces it
        # as its own stream event rather than <think> tags in the text.
        # Dropping it meant a local model could think for 40s with nothing
        # on screen.
        if chunk.get('reasoning') and isinstance(chunk.get('reasoningText'), str):
            text = chunk['reasoningText']
            if not text:
                return None
            return Event(type=EventType.THINKING, session_id=session_id, message=text, timestamp=now)

        # Text delta from content block — skip these, we use data+delta instead.
        # But tool use events also come through 'event' — handle those.
        if 'event' in chunk:
            evt = chunk['event']
            # Tool use start.
            if 'contentBlockStart' in evt:
                start = evt['contentBlockStart'].get('start', {})
                if 'toolUse' in start:
                    tu = start['toolUse']
                    _state.setdefault('tool_args', {})[tu.get('toolUseId', '')] = {}
                    return Event(
                        type=EventType.TOOL_CALL,
                        session_id=session_id,
                        tool_call=ToolCall(id=tu.get('toolUseId', ''), name=tu.get('name', ''), args={}),
                        timestamp=now,
                    )
            # Other events — skip.
            return None

        # Tool use streaming — accumulate input args.
        if chunk.get('type') == 'tool_use_stream':
            current = chunk.get('current_tool_use', {})
            tool_id = current.get('toolUseId', '')
            args = _parse_tool_input(current.get('input', '{}'))
            # One chunk arrives per streamed fragment of the arguments, and
            # partial JSON parses to the same args many times over. Emit
            # only when what we can show changes.
            seen = _state.setdefault('tool_args', {})
            if seen.get(tool_id) == args:
                return None
            seen[tool_id] = args
            return Event(
                type=EventType.TOOL_CALL,
                session_id=session_id,
                tool_call=ToolCall(id=tool_id, name=current.get('name', ''), args=args),
                timestamp=now,
            )

        # Text delta. Strands sends each fragment once, as an increment
        # (streaming.py's TextStreamEvent), so emit it as is. This used to
        # treat it as the text so far and drop a fragment equal to the one
        # before it: "77" came out as "7".
        if 'data' in chunk and 'delta' in chunk:
            delta = chunk['delta'].get('text', '')
            if delta:
                # A <think> tag can be split across fragments; hold back a
                # trailing piece that could be the start of one.
                new_text = _state.pop('tag_carry', '') + delta
                for tag in ('<think>', '</think>'):
                    for n in range(len(tag) - 1, 0, -1):
                        if new_text.endswith(tag[:n]):
                            _state['tag_carry'] = tag[:n]
                            new_text = new_text[:-n]
                            break
                    if 'tag_carry' in _state:
                        break

                # <think>...</think> markers can arrive split across
                # multiple deltas, and a single delta can itself
                # straddle the boundary (e.g. "...done thinking</think>
                # Hello!" all in one fragment) — classifying that whole
                # fragment as one type either leaks real response text
                # into a THINKING bubble or vice versa. Split at every
                # tag boundary found in this fragment instead, carrying
                # in_think across calls for boundaries split across
                # separate deltas.
                in_think = _state.get('in_think', False)
                segments: list[tuple[bool, str]] = []
                remaining = new_text
                cur = in_think
                while remaining:
                    tag = '</think>' if cur else '<think>'
                    idx = remaining.find(tag)
                    if idx == -1:
                        segments.append((cur, remaining))
                        remaining = ''
                    else:
                        before = remaining[:idx]
                        if before:
                            segments.append((cur, before))
                        cur = not cur
                        remaining = remaining[idx + len(tag):]
                _state['in_think'] = cur

                events = [
                    Event(
                        type=EventType.THINKING if is_think else EventType.MESSAGE,
                        session_id=session_id,
                        message=text,
                        timestamp=now,
                    )
                    for is_think, text in segments if text
                ]
                if events:
                    _state['streamed_any'] = True
                if not events:
                    return None
                return events if len(events) > 1 else events[0]
            return None

        # Final message — check for tool results.
        if 'message' in chunk:
            msg = chunk['message']
            content = msg.get('content', '')
            if isinstance(content, list):
                # Check for tool result.
                for c in content:
                    if isinstance(c, dict) and 'toolResult' in c:
                        tr = c['toolResult']
                        result_text = ''
                        if isinstance(tr.get('content', []), list):
                            result_text = ' '.join(
                                ct.get('text', '') for ct in tr['content'] if isinstance(ct, dict)
                            )
                        # Strands' own ToolResult.status ("success"/"error")
                        # is a tool-agnostic success signal — works for the
                        # shell tool's exit_code as much as the editor,
                        # calculator, or any task tool, none of which have
                        # a real exit code. Previously this went unset
                        # entirely, so the frontend had no way to tell a
                        # failed tool call from a successful one and
                        # rendered every result identically.
                        failed = tr.get('status') == 'error'
                        return Event(
                            type=EventType.TOOL_RESULT,
                            session_id=session_id,
                            message=result_text,
                            data=tr,
                            tool_result=ToolResult(
                                tool_call_id=tr.get('toolUseId', ''),
                                stdout='' if failed else result_text,
                                stderr=result_text if failed else '',
                                exit_code=1 if failed else 0,
                                error=result_text if failed else '',
                            ),
                            timestamp=now,
                        )
                # Regular content blocks — extract text.
                text = ''.join(c.get('text', '') for c in content if isinstance(c, dict))
            else:
                text = str(content)

            # This chunk's text is the fully-assembled turn — the same
            # text the 'data'+'delta' branch above already streamed
            # piece by piece. Re-emitting it here duplicated every
            # response ("Hello!... " appearing once streamed in and then
            # again in full). Only emit it if nothing was actually
            # streamed this turn (a non-streaming provider that only
            # ever sends this one final chunk).
            if _state.get('streamed_any'):
                return None

            # Check if it's a thinking block.
            if '<think>' in text:
                # Extract thinking and response separately.
                parts = text.split('</think>')
                if len(parts) > 1:
                    return Event(
                        type=EventType.MESSAGE,
                        session_id=session_id,
                        message=parts[-1].strip(),
                        timestamp=now,
                    )
            return Event(
                type=EventType.MESSAGE,
                session_id=session_id,
                message=text,
                timestamp=now,
            )

        # Result — final completion. No event here: _run_agent already
        # broadcasts its own "Agent finished." once the stream loop ends
        # without cancellation, and this chunk always precedes that —
        # emitting one here too was producing the message twice per turn.
        if 'result' in chunk:
            return None

        # Fallback — any dict with text-like content.
        for key in ('text', 'content', 'output'):
            if key in chunk:
                return Event(
                    type=EventType.MESSAGE,
                    session_id=session_id,
                    message=str(chunk[key]),
                    timestamp=now,
                )

        return None

    # ── start() helpers ──────────────────────────────────────────────────
    # Extracted from start(), which used to do all of this inline as one
    # ~10-job function (task lookup/assignment, prompt assembly, working-
    # dir resolution, tool assembly, model construction, sandboxing,
    # runtime resolution). Each helper below is a self-contained,
    # pure(-ish) step with no dependency on Agent/Session construction
    # order — that part stays inline in start() itself, since the
    # intervention handler's `lambda: session.mode` relies on Python's
    # late-binding closures to read `session` before it's actually
    # assigned (Agent must be built first, since Session's constructor
    # takes the already-built Agent as `_agent`), which is exactly the
    # kind of ordering-sensitive code not worth pulling into a helper
    # that could accidentally reorder it.

    # Statuses a writer session claiming a task auto-transitions out of.
    # Not just "open" — a freshly created task defaults to 'draft'
    # (task/models.py), so restricting this to 'open' meant a task
    # someone started an agent on straight from draft (the common case)
    # never visibly showed as being worked at all. blocked is included
    # too: an agent resuming after answering a blocker is very much
    # back to in_progress, not still blocked.
    _AUTO_START_STATUSES = ("draft", "open", "planned", "blocked")

    @classmethod
    def _claim_task(cls, store: Any, task: Any, session_id: str) -> None:
        """A writer session taking on a task — starting with it, or
        adopting it mid-session via maybe_adopt_task — always assigns
        it and moves it to in_progress unless it's already past that
        point (in_progress/review/done/abandoned)."""
        store.assign(task.id, session_id)
        if task.status.value in cls._AUTO_START_STATUSES:
            from agent_knots.task.models import TaskStatus
            store.set_status(task.id, TaskStatus("in_progress"))

    def _resolve_task_context(
        self, session_id: str, task_id: str | None, advisory: bool = False,
    ) -> str:
        """Fetch the task's prompt context and, if found, claim it for
        this session — a task should never sit assigned-to-a-session but
        still sitting in a not-yet-started status.

        An advisory session skips this: assign() is last-writer-wins, so
        an advisory reviewer claiming assigned_to would knock the actual
        writer off the task the moment it starts, and it has no business
        forcing a task into 'in_progress' just by observing it.
        """
        if not task_id:
            return ""
        from agent_knots.storage import task_store

        store = task_store()
        task = store.get(task_id)
        if not task:
            return ""
        if not advisory:
            self._claim_task(store, task, session_id)
        return _build_task_prompt(task)

    def maybe_adopt_task(self, session_id: str, task_id: str) -> None:
        """A session started with no task_id adopts the first task it
        creates or logs progress/status on — so the goal rail (and Task
        Detail's "who's working on this") reflect a task an agent picks
        up mid-session the same as one it was started with.

        Only fires once: a session already tied to a task keeps that
        task even if it later touches a second one, rather than the
        goal rail silently swapping out from under whoever's watching.
        Advisory sessions are excluded for the same reason
        _resolve_task_context excludes them from assign() — an advisory
        reviewer touching a task has no business claiming it.
        """
        session = self._sessions.get(session_id)
        if session is None or session.task_id or session.advisory:
            return
        session.task_id = task_id
        from agent_knots.storage import task_store

        store = task_store()
        task = store.get(task_id)
        if task:
            self._claim_task(store, task, session_id)

    def attach_task(self, session_id: str, task_id: str) -> Session:
        """Attach task (and, for scratch sessions, workspace) metadata to an
        already-running session without changing its working directory or
        worktree, which are bound at session start.

        Validates task existence, dependencies, workspace compatibility,
        and single-writer ownership before mutating session or task state.
        """
        session = self._sessions.get(session_id)
        if session is None:
            raise KeyError(f"Session {session_id!r} not found")
        if session.role == "lead" or session.advisory:
            raise ValueError("Lead and advisory sessions cannot be attached to a task.")
        if session.task_id:
            raise ValueError(f"Session is already attached to task {session.task_id}.")

        from agent_knots.storage import project_store, task_store

        store = task_store()
        task = store.get(task_id)
        if task is None:
            raise KeyError(f"Task {task_id!r} not found")

        unmet = store.unmet_dependencies(task)
        if unmet:
            blockers = ", ".join(f"{t.id} ({t.title})" for t in unmet)
            raise ValueError(f"Cannot attach — task is blocked by unfinished dependencies: {blockers}")

        conflict = next(
            (s for s in self.active if s.id != session_id and s.task_id == task.id and not s.advisory),
            None,
        )
        if conflict is not None:
            raise ValueError(f"An agent ({conflict.id}) is already working on this task.")

        task_project = task.project or ""
        if task_project and project_store().get(task_project) is None:
            task_project = ""
        if session.project_id and task_project and session.project_id != task_project:
            raise ValueError(
                f"Task {task.id} is in workspace '{task_project}', but this session is in '{session.project_id}'."
            )

        was_scratch = not session.project_id
        session.task_id = task.id
        if was_scratch and task_project:
            session.project_id = task_project

        self._claim_task(store, task, session_id)
        # Refresh task/workspace context for subsequent turns.
        session._task_context = self._resolve_task_context(session_id, task.id, advisory=True)
        session._previous_context = _previous_context(task.id)
        if was_scratch and session.project_id:
            session._workspace_context = self._build_workspace_context(session.project_id)
            proj = project_store().get(session.project_id)
            if proj and proj.repository:
                note = (
                    "This conversation started as a scratch chat and now has task metadata "
                    f"attached ({task.id}). Its working directory is still its scratch folder, "
                    "not the workspace repository — start a new workspace session when repo edits are needed."
                )
                if note not in session._prompt_notes:
                    session._prompt_notes.append(note)

        self._snapshot(session)
        recorder = self._recorder()
        if recorder is not None:
            recorder.record_snapshot(session.id, self._session_meta(session))
            recorder.flush()

        suffix = " (metadata attached; working directory unchanged)" if was_scratch and session.project_id else ""
        session._broadcast(Event(
            type=EventType.STATE_CHANGE,
            session_id=session.id,
            message=f"Attached to task {task.id}: {task.title}{suffix}.",
        ))
        return session

    async def handoff_to_workspace(
        self,
        session_id: str,
        *,
        project_id: str,
        task_id: str | None = None,
        mode: str = "assistant",
        prompt: str = "",
    ) -> Session:
        """Start a fresh workspace-bound session (with its own repo working
        directory / git worktree) seeded with a compact transcript summary
        from an existing scratch conversation."""
        source = self._sessions.get(session_id)
        if source is None:
            raise KeyError(f"Session {session_id!r} not found")

        from agent_knots.storage import project_store

        if project_store().get(project_id) is None:
            raise KeyError(f"Workspace {project_id!r} not found")

        excerpt_lines: list[str] = []
        for evt in source._history:
            if evt.type == EventType.USER and (evt.message or "").strip():
                excerpt_lines.append(f"User: {evt.message.strip()}")
            elif evt.type == EventType.MESSAGE and (evt.message or "").strip():
                excerpt_lines.append(f"Assistant: {evt.message.strip()}")

        parts: list[str] = []
        if excerpt_lines:
            recent = excerpt_lines[-12:]
            transcript = "\n\n".join(recent)
            if len(transcript) > 4000:
                transcript = "…\n" + transcript[-4000:]
            parts.append(
                f"Context carried over from scratch conversation {source.name} ({source.id}):\n\n"
                f"{transcript}"
            )
        if prompt.strip():
            parts.append(prompt.strip())
        elif not task_id and parts:
            parts.append("Continue from the discussion above in this workspace.")

        handoff_prompt = "\n\n".join(parts)
        new_session = await self.start(
            mode=mode,
            task_id=task_id,
            project_id=project_id,
            task_description=handoff_prompt,
        )
        source._broadcast(Event(
            type=EventType.STATE_CHANGE,
            session_id=source.id,
            message=f"Continued in workspace session {new_session.name} ({new_session.id}).",
        ))
        return new_session

    @staticmethod
    def prompt_context(session: Session) -> Any:
        """What the prompt builder (prompts.py) needs for this session."""
        from agent_knots.prompts import PromptContext

        return PromptContext(
            role=session.role, session_id=session.id, mode=session.mode,
            project_id=session.project_id,
            working_dir=session.working_dir, session_prompt=session._base_prompt,
            workspace_context=session._workspace_context, task_context=session._task_context,
            previous_context=session._previous_context, notes=list(session._prompt_notes),
        )

    def prompt_layers(self, session_id: str) -> list[Any]:
        """The session's system prompt as it would be built now, layer by layer."""
        session = self._sessions.get(session_id)
        if session is None:
            raise ValueError(f"session {session_id!r} not found")
        from agent_knots.prompts import build_layers

        return build_layers(self.prompt_context(session))

    def refresh_prompt(self, session: Session) -> None:
        """Rebuild the agent's system prompt from its stored parts and the
        current settings. Never raises: a prompt problem must not stop a turn."""
        if session._agent is None:
            return
        from agent_knots.prompts import build_prompt

        try:
            prompt = build_prompt(self.prompt_context(session))
        except Exception:
            logger.exception("couldn't rebuild the prompt for %s", session.id)
            return
        if prompt != getattr(session._agent, "system_prompt", None):
            session._agent.system_prompt = prompt

    @staticmethod
    def _build_workspace_context(project_id: str | None) -> str:
        """Fetch the workspace's prompt context, if project_id names one.

        Without this, a workspace-attached session had no way to know
        it was in a workspace at all — not its name, not its
        description, nothing — beyond whatever it could infer from
        files already sitting in its own working directory.
        """
        if not project_id:
            return ""
        from agent_knots.storage import project_store

        project = project_store().get(project_id)
        if not project:
            return ""
        return _build_workspace_prompt(project)

    async def _ensure_branch(
        self,
        working_dir: str | None,
        project_id: str | None,
        task_id: str | None,
        session_id: str,
        advisory: bool,
        *,
        session_name: str = "",
        prompt: str = "",
    ) -> BranchResult:
        """Give this session its own branch in its own git worktree, if
        that's possible here.

        Writers work in a worktree under config.worktrees_dir(), so the
        user's own checkout never moves and two agents on different tasks
        never share a working tree. A task keeps one branch (stored on
        Task.branch) and one worktree across sessions, so resuming it
        lands back on the same uncommitted work.

        Advisory sessions never branch: they read the writer's worktree.

        Every "no" is a skip carrying a reason, never an exception — a
        git problem is not a reason to refuse to start an agent.
        """
        task = None
        if task_id:
            from agent_knots.storage import task_store

            task = task_store().get(task_id)

        if advisory:
            result = BranchResult(skipped_reason="advisory session shares the writer's branch")
            if task and working_dir and is_repo(Path(working_dir)):
                writer_tree = worktree_for_branch(Path(working_dir), task_branch(task))
                if writer_tree is not None:
                    result.worktree = str(writer_tree)
            return result
        if not working_dir:
            return BranchResult(skipped_reason="no working directory")

        repo = Path(working_dir)
        # Checked up front so the skip reason is the accurate one —
        # resolving a base branch in a non-repo also fails, but "no base
        # branch" would misdescribe why.
        if not is_repo(repo):
            return BranchResult(skipped_reason="not a git repository")

        # Choosing a name and creating its branch must be one step: two
        # sessions picking a name at once (two same-titled tasks spawned
        # together) would otherwise both take knots/<title>.
        async with self._branch_lock:
            return await self._ensure_branch_locked(
                repo, project_id, task, session_id, session_name, prompt,
            )

    async def _ensure_branch_locked(
        self, repo: Path, project_id: str | None, task: Any, session_id: str,
        session_name: str, prompt: str,
    ) -> BranchResult:
        name = self._branch_name_for(repo, task, session_id, session_name, prompt)

        # One writer per branch: a second session on the same task would
        # share its worktree and fight over the files.
        owner = next(
            (s for s in self._sessions.values() if s.branch == name and not s.advisory), None,
        )
        if owner is not None:
            return BranchResult(
                skipped_reason=f"branch {name} is already checked out by session {owner.id}",
            )

        base = self._resolve_base_branch(repo, project_id)
        if not base:
            return BranchResult(skipped_reason="no base branch (detached HEAD?)")

        from agent_knots.config import worktrees_dir

        dest = worktree_path(worktrees_dir(), repo, name)
        result = await ensure_worktree_async(repo, name, base, dest)
        if result.skipped_reason is None:
            if task is not None and not task.branch:
                self._remember_task_branch(task.id, name)
            return result

        # Worktrees unavailable (very old git, odd filesystem): fall back
        # to checking the branch out in place, as before worktrees.
        return await self._ensure_branch_in_place(repo, name, base, task)

    def _branch_name_for(
        self, repo: Path, task: Any, session_id: str, session_name: str, prompt: str,
    ) -> str:
        """Readable branch name: the task's (stored on the task once
        chosen), or the agent's name plus what it was asked to do."""
        if task is not None:
            if task.branch:
                return task.branch
            # Tasks from before Task.branch resume on their legacy branch.
            legacy = session_branch_name(task.id, task.title, session_id)
            if branch_exists(repo, legacy):
                return legacy
            return unique_branch_name(repo, task_branch_name(task.title))
        desired = adhoc_branch_name(session_name or f"session-{session_id}", prompt)
        return unique_branch_name(repo, desired)

    @staticmethod
    def _remember_task_branch(task_id: str, name: str) -> None:
        try:
            from agent_knots.storage import task_store

            store = task_store()
            task = store.get(task_id)
            if task is not None and not task.branch:
                task.branch = name
                store.update(task)
        except Exception:
            pass

    async def _ensure_branch_in_place(
        self, repo: Path, name: str, base: str, task: Any,
    ) -> BranchResult:
        """Pre-worktree behaviour: check the branch out in the repo itself.
        Only reached when `git worktree add` fails."""
        owner = self._repo_writers.get(str(repo))
        if owner is not None and owner in self._sessions:
            return BranchResult(skipped_reason=f"repo already checked out by session {owner}")
        # An earlier session can leave unreviewed work uncommitted on its
        # knots/ branch; branching from base would carry those files onto
        # this branch (git checkout semantics). Flag it instead.
        leftover = current_branch(repo)
        if leftover and leftover != name and leftover.startswith("knots/") and is_dirty(repo):
            return BranchResult(
                skipped_reason=(
                    f"uncommitted changes from an earlier session are still on {leftover}; "
                    "review or discard them first"
                ),
            )
        result = await ensure_session_branch_async(repo, name, base)
        if result.skipped_reason is None and task is not None and not task.branch:
            self._remember_task_branch(task.id, name)
        return result

    @staticmethod
    def _resolve_base_branch(repo: Path, project_id: str | None) -> str:
        """Workspace's configured default_branch > whatever is checked
        out > "" (caller treats as unbranchable)."""
        if project_id:
            from agent_knots.storage import project_store

            proj = project_store().get(project_id)
            if proj and proj.default_branch and branch_exists(repo, proj.default_branch):
                return proj.default_branch
        return current_branch(repo) or ""

    def _announce_branch(self, session: Session, result: BranchResult) -> None:
        """Surface the branch outcome to the UI and, when there's a task,
        to its progress log.

        The progress entry keeps the branch on the task's own record, so
        the task says where its work went even after its sessions are
        cleaned out of history.
        """
        if result.name:
            message = f"Working on branch {result.name} (from {result.base})."
        elif result.skipped_reason == "not a git repository":
            message = "No repo attached."
        else:
            message = f"No session branch: {result.skipped_reason}."

        session._broadcast(Event(
            type=EventType.STATE_CHANGE,
            session_id=session.id,
            message=message,
            data={"branch": result.name, "branch_base": result.base},
        ))

        if not (session.task_id and result.name):
            return
        try:
            from agent_knots.storage import task_store
            from agent_knots.task.models import ProgressEntry

            task_store().log_progress(session.task_id, ProgressEntry(
                entry=f"Branch {result.name} created from {result.base}."
                      if result.created else f"Resumed on branch {result.name}.",
                caller=session.id,
            ))
        except Exception:
            # Never let progress bookkeeping stop a session starting.
            pass

    def _resolve_credential_env(
        self, task_id: str | None, session_id: str,
    ) -> tuple[_SessionCredentialEnv | None, list[str]]:
        """Resolve the task's required_credentials into env vars, if
        there's a vault and a task that names any.

        Returns (None, []) whenever there's nothing to inject — no
        vault configured, no task, or a task with no
        required_credentials — so the caller can skip wiring an
        env_provider into the shell tool at all rather than plumbing
        through an always-empty one.
        """
        if not (self.vault and task_id):
            return None, []
        from agent_knots.storage import task_store

        task = task_store().get(task_id)
        if not task or not task.required_credentials:
            return None, []

        cred_env = _SessionCredentialEnv(self.vault, task.required_credentials, caller=session_id)
        _, problems = cred_env.resolve()
        return cred_env, problems

    def _announce_credential_problems(self, session: Session, problems: list[str]) -> None:
        """Surface missing/locked credentials the same way branch
        outcomes are surfaced: a UI event plus a task progress entry, so
        the gap is visible even after the session that hit it ends."""
        if not problems:
            return
        message = "Unavailable credentials: " + "; ".join(problems)
        session._broadcast(Event(
            type=EventType.STATE_CHANGE,
            session_id=session.id,
            message=message,
        ))
        if not session.task_id:
            return
        try:
            from agent_knots.storage import task_store
            from agent_knots.task.models import ProgressEntry

            task_store().log_progress(session.task_id, ProgressEntry(
                entry=message, caller=session.id,
            ))
        except Exception:
            pass

    @staticmethod
    def _resolve_working_dir(
        working_dir: str | None, project_id: str | None, session_id: str,
    ) -> str:
        """explicit > workspace repo > a fresh per-session workdir.

        Always returns a real, existing directory — never None/empty.
        A session with no explicit working_dir and no project attached
        used to fall through to no working directory at all, which
        meant no sandbox, which meant its shell/editor tools fell back
        to strands_tools' raw, unbounded versions operating on wherever
        the agent-knots server process itself happened to be running
        from (confirmed live: this wrote a file straight into this
        project's own repo during testing). config.session_workdir()
        gives every session somewhere real and contained instead.
        """
        if working_dir:
            return working_dir
        if project_id:
            from agent_knots.storage import project_store

            proj = project_store().get(project_id)
            if proj and proj.repository:
                return proj.repository

        from agent_knots.config import session_workdir

        return str(session_workdir(session_id))

    def _build_tools(
        self, tools: list[Any] | None, resolved_working_dir: str | None, session_id: str,
        project_id: str | None = None, *, is_child: bool = False, role: str = "",
        cancel_signal_provider: Any = None, container: Any = None,
    ) -> list[Any]:
        """Default tools + enabled custom tools from the registry, plus
        the subagent tools (spawn_agent and friends) for top-level
        sessions — subagents don't spawn their own. Must run
        before the Agent is constructed — Strands reads the tools list
        at construction time, so appending afterward has no effect."""
        from agent_knots.tools.defaults import auto_approve_tools
        from agent_knots.tools.registry import ToolRegistry

        auto_approve_tools()
        registry = ToolRegistry()
        all_tools = list(tools or []) + registry.list_enabled(
            cwd=resolved_working_dir, cancel_signal_provider=cancel_signal_provider,
            container=container,
        )

        # create_task/read_task/list_tasks/update_task_status/log_progress,
        # if enabled, get swapped for session-aware versions — same
        # by-name-swap technique as the sandboxed shell/editor tools
        # below. Handles workspace scoping, auto-stop/role-trigger side
        # effects on status changes, and task adoption for a taskless
        # session — see make_session_aware_task_tools's docstring.
        from agent_knots.task.tools import make_session_aware_task_tools
        session_aware = {
            t.__name__: t
            for t in make_session_aware_task_tools(self, session_id, project_id or "")
        }
        all_tools = [session_aware.get(getattr(t, "__name__", ""), t) for t in all_tools]

        from agent_knots.session.features import make_ask_user_tool
        from agent_knots.session.subagents import make_subagent_tools

        if not is_child:
            all_tools.extend(make_subagent_tools(self, session_id))
        all_tools.append(make_ask_user_tool(self, session_id))

        from agent_knots import runs
        from agent_knots.tool_output import make_read_output_tool

        all_tools.append(make_read_output_tool(session_id, lambda: runs.load().tool_output_chars))

        from agent_knots.memory.settings import load as load_memory_settings
        from agent_knots.memory.tools import make_memory_tools

        if load_memory_settings().enabled:
            all_tools.extend(make_memory_tools(self, session_id, project_id))

        from agent_knots.knowledge.settings import load as load_knowledge_settings
        from agent_knots.knowledge.tools import make_knowledge_tools

        if load_knowledge_settings().enabled:
            all_tools.extend(make_knowledge_tools(self, session_id, project_id, role))
        return all_tools

    def _make_retry_strategy(self, session_id: str) -> Any:
        from agent_knots import runs

        def notify(attempt: int, max_attempts: int, delay: float) -> None:
            session = self._sessions.get(session_id)
            if session is None:
                return
            delay = math.ceil(delay)
            unit = "second" if delay == 1 else "seconds"
            session._broadcast(Event(
                type=EventType.STATE_CHANGE,
                session_id=session_id,
                message=(
                    f"Model not responding. Retrying in {delay:g} {unit} "
                    f"(attempt {attempt} of {max_attempts})."
                ),
            ))

        return runs.load().make_retry_strategy(on_retry=notify)

    async def _build_session_model(self, provider: Any, session_id: str) -> tuple[Any, Any]:
        """Build the primary model and any explicitly configured failover."""
        from agent_knots import runs

        settings = runs.load()
        context_tokens, _ = await asyncio.to_thread(
            runs.context_tokens, provider.model, provider.base_url, provider.api_key,
        )
        primary = self._build_model_instance(
            provider, context_tokens=context_tokens, session_id=session_id,
        )
        if not settings.failover_provider:
            return primary, settings

        from agent_knots.provider import resolve_provider_profile

        fallback_provider = resolve_provider_profile(settings.failover_provider)
        if fallback_provider is None or not fallback_provider.api_key:
            raise ValueError(
                f"Failover provider {settings.failover_provider!r} is not configured. "
                "Choose a provider in Settings → Models or turn failover off."
            )
        if runs.bare_model(fallback_provider.model) == runs.bare_model(provider.model):
            raise ValueError("Failover needs a different model ID from the primary provider.")
        fallback_tokens, _ = await asyncio.to_thread(
            runs.context_tokens,
            fallback_provider.model,
            fallback_provider.base_url,
            fallback_provider.api_key,
        )
        fallback = self._build_model_instance(
            fallback_provider, context_tokens=fallback_tokens, session_id=session_id,
        )
        from agent_knots.session.routing_spike import (
            build_failover_router,
            comparable_context_windows,
        )

        if not comparable_context_windows([primary, fallback]):
            raise ValueError(
                "Failover providers must have matching context windows. "
                f"Primary is {context_tokens}; fallback is {fallback_tokens}. "
                "Set both in Settings → Models or turn failover off."
            )
        return build_failover_router([primary, fallback], max_switches=1), settings

    @staticmethod
    def _build_model_instance(
        provider: Any, *, context_tokens: int | None = None, session_id: str = "",
    ) -> Any:
        """Strands expects a model instance, not a config dict — for
        OpenAI-compatible providers, that's OpenAIModel with client_args.
        context_tokens, if given, is the model's context size."""
        from strands.models.model import CacheConfig

        from agent_knots.provider import is_local_base_url

        client_args: dict[str, Any] = {"max_retries": 0}
        if provider.api_key:
            client_args["api_key"] = provider.api_key
        elif is_local_base_url(provider.base_url):
            client_args["api_key"] = "local"
        if provider.base_url:
            client_args["base_url"] = provider.base_url

        config: dict[str, Any] = {}
        if context_tokens:
            config["context_window_limit"] = context_tokens
        from agent_knots import runs

        settings = runs.load()
        if settings.prompt_cache:
            retention = settings.prompt_cache_retention or None
            if urlparse(provider.base_url or "").hostname == "api.mistral.ai":
                retention = None
            config["cache_config"] = CacheConfig(
                cache_key=f"agent-knots-{session_id}" if session_id else None,
                ttl=retention,
            )
        return _build_compatible_openai_model(
            model_id=provider.model, client_args=client_args or None, **config
        )

    def _writer_busy(self, working_dir: str, own_id: str) -> bool:
        """Whether a non-advisory session working in working_dir is mid-turn,
        for run_check: it mustn't put back an edit made at the same time."""
        want = os.path.realpath(working_dir)
        return any(
            s.id != own_id and not s.advisory and s.working_dir
            and os.path.realpath(s.working_dir) == want and s._writer_turn_active
            for s in self.active
        )

    @staticmethod
    def _maybe_create_sandbox(resolved_working_dir: str | None) -> tuple[Any, list[int]]:
        """Returns (sandbox-or-None, a fresh background_pids list) — the
        list is always created here (even with no sandbox) since the
        caller hands it to both the shell tool closure and the Session
        as the same object regardless."""
        background_pids: list[int] = []
        if not resolved_working_dir:
            return None, background_pids
        from agent_knots.isolation import create_sandbox
        return create_sandbox(str(resolved_working_dir)), background_pids

    @staticmethod
    def _swap_sandboxed_tools(
        all_tools: list[Any], ws_sandbox: Any, session_id: str, background_pids: list[int],
        env_provider: Any = None, cancel_signal_provider: Any = None,
        container: Any = None,
    ) -> list[Any]:
        """Swap in sandboxed shell/editor tools if we have a workspace."""
        if not (ws_sandbox and ws_sandbox.exists):
            return all_tools
        from agent_knots.sandbox_tools import make_sandboxed_editor, make_sandboxed_shell

        ws = ws_sandbox.workspace_dir
        sb_shell = make_sandboxed_shell(
            ws, max_output=ws_sandbox.max_output,
            session_id=session_id, background_pids=background_pids,
            env_provider=env_provider, cancel_signal_provider=cancel_signal_provider,
            container=container,
        )
        sb_editor = make_sandboxed_editor(ws, max_file_size=ws_sandbox.max_file_size)
        return [
            sb_shell if getattr(t, '__name__', '') == 'shell'
            else sb_editor if getattr(t, '__name__', '') == 'editor'
            else t
            for t in all_tools
        ]

    @staticmethod
    def _register_hooks(agent: Agent, session: Session, task_id: str | None) -> None:
        """Cost tracking + auto progress logging, plus the steering hook
        for criteria validation if this session is task-attached."""
        from agent_knots.hooks import register_session_hooks
        register_session_hooks(agent, session)

        if task_id:
            from agent_knots.session.features import register_steering_hook
            register_steering_hook(agent, task_id, session)

    @staticmethod
    def _resolve_runtime_type(runtime_override: str, project_id: str | None) -> str:
        """explicit override > workspace setting > global setting."""
        if runtime_override:
            return runtime_override
        if project_id:
            from agent_knots.storage import project_store

            proj = project_store().get(project_id)
            if proj and proj.runtime:
                return proj.runtime
        from agent_knots.session.runtime import get_runtime_type
        return get_runtime_type()

    @staticmethod
    async def _apply_offline_policy(name: str) -> tuple[str, Any] | None:
        """Settings → Models → "When a provider is offline", applied as an
        agent starts. Returns a (name, ProviderConfig) to start on instead,
        or None to go ahead; raises if the policy says not to start."""
        from agent_knots.settings import load as load_settings

        policy = load_settings().offline_policy
        if policy == "try":
            return None
        try:
            from agent_knots.cockpit.web.routes.models import check_models

            health = await check_models()
        except Exception:
            return None
        state = next((h["state"] for h in health if h["name"] == name), None)
        if state is None or state == "online":
            return None
        if policy == "stop":
            raise RuntimeError(
                f"The {name} provider is {state}, so the agent wasn't started. "
                "Settings → Models says not to start agents on an offline provider."
            )
        from agent_knots.provider import resolve_provider_profile

        for h in health:
            if h["state"] == "online" and h["name"] != name:
                cfg = resolve_provider_profile(h["name"])
                if cfg is None and h["name"] == "primary":
                    continue
                if cfg is not None and cfg.is_configured:
                    return h["name"], cfg
        return None

    @staticmethod
    def _provider_name_for_session(role_key: str, project_id: str | None) -> str:
        """Which provider a session with no explicit model ends up on, by
        name, following _resolve_provider_for_session's tiers, then the
        default. "primary" when no profiles are saved (what the sidebar
        calls the env/settings one); "environment" for the environment
        variables' config beside saved profiles."""
        from agent_knots.provider import ENV_PROVIDER, env_provider
        from agent_knots.settings import load as load_settings

        try:
            s = load_settings()
            names = {p.name for p in s.providers}
            if not names:
                return "primary"
            has_env = env_provider() is not None
            if has_env:
                names.add(ENV_PROVIDER)
            routed = SessionManager._routed_provider_name(role_key, project_id)
            if routed in names:
                return routed
            if s.default_provider in names:
                return s.default_provider
            return ENV_PROVIDER if has_env else ""
        except Exception:
            return ""

    @staticmethod
    def _routed_provider_name(role_key: str, project_id: str | None) -> str:
        """The provider name the tiers pick, before the default: the
        lead's routing for a lead; otherwise the workflow role's, the
        workspace's, then spawned agents' routing. "" if none is set."""
        from agent_knots.settings import load as load_settings

        s = load_settings()
        if role_key == "lead":
            return s.lead_provider
        if role_key:
            from agent_knots.workflows.store import WorkflowStore

            roles = WorkflowStore().for_project(project_id).roles
            role = next((r for r in roles if r.key == role_key), None)
            if role and role.provider:
                return role.provider
        if project_id:
            from agent_knots.storage import project_store

            proj = project_store().get(project_id)
            if proj and proj.provider:
                return proj.provider
        return s.agent_provider

    @staticmethod
    def _resolve_provider_for_session(
        role_key: str, project_id: str | None,
    ) -> tuple[str, str, str | None] | None:
        """Resolve a provider profile by name from the tiered config:
        role override > workspace override. Returns (model, api_key,
        base_url) from the named profile, or None if neither tier has a
        provider set (fall through to global default / env vars).

        Mirrors _resolve_runtime_type's pattern: most specific wins.
        """
        from agent_knots.provider import resolve_provider, resolve_provider_profile
        from agent_knots.settings import load as load_settings

        routing = load_settings()
        # A lead runs on the lead's provider/model (Settings → Models → Who
        # runs what), when either is set.
        if role_key == "lead" and (routing.lead_provider or routing.lead_model):
            cfg = (
                resolve_provider_profile(routing.lead_provider)
                if routing.lead_provider
                else resolve_provider()
            )
            if cfg:
                return (routing.lead_model or cfg.model, cfg.api_key, cfg.base_url)

        # Role tier — a role-triggered session (Planner/Builder/Reviewer)
        # can specify its own provider and/or model override.
        if role_key:
            from agent_knots.workflows.store import WorkflowStore

            roles = WorkflowStore().for_project(project_id).roles
            role = next((r for r in roles if r.key == role_key), None)
            if role and (role.provider or role.model):
                cfg = (
                    resolve_provider_profile(role.provider)
                    if role.provider
                    else resolve_provider()
                )
                if cfg:
                    # role.model overrides the profile's model if set —
                    # lets a role pick a profile (or default) and swap just the model.
                    m = role.model or cfg.model
                    return (m, cfg.api_key, cfg.base_url)

        # Workspace tier — a workspace can default to a specific provider
        # so all sessions in it use it without per-session config.
        if project_id:
            from agent_knots.storage import project_store

            proj = project_store().get(project_id)
            if proj and proj.provider:
                cfg = resolve_provider_profile(proj.provider)
                if cfg:
                    return (cfg.model, cfg.api_key, cfg.base_url)

        # Spawned agents' provider/model (Who runs what), for any non-lead.
        if role_key != "lead" and (routing.agent_provider or routing.agent_model):
            cfg = (
                resolve_provider_profile(routing.agent_provider)
                if routing.agent_provider
                else resolve_provider()
            )
            if cfg:
                return (routing.agent_model or cfg.model, cfg.api_key, cfg.base_url)

        return None


def _parse_tool_input(raw: str) -> dict:
    """Parse a tool input JSON string, returning empty dict on failure."""
    import json as _json
    try:
        return _json.loads(raw) if raw and raw != '{}' else {}
    except (_json.JSONDecodeError, TypeError):
        return {}


def _hint_query(task_id: str | None) -> str:
    """What a task is about, for picking start hints: its title,
    description and criteria. Not the full task prompt: its status lines,
    review-gate notes and progress log drown the subject, and the
    reranker then scores every memory and doc near zero."""
    if not task_id:
        return ""
    from agent_knots.storage import task_store

    task = task_store().get(task_id)
    if task is None:
        return ""
    parts = [task.title, task.description, *task.acceptance_criteria]
    return "\n".join(p.strip() for p in parts if p and p.strip())


def _build_task_prompt(task: Any) -> str:
    """Build a task context block for the system prompt."""
    from agent_knots.task.models import Task as TaskModel
    t: TaskModel = task
    parts = [
        "## Current Task",
        f"Task ID: {t.id}",
        f"Title: {t.title}",
        f"Status: {t.status.value}",
        f"Priority: {t.priority.value}",
    ]
    if t.review_gate.value != "none":
        parts.append(
            "\nThis task requires a review step: move it to 'review' status "
            "first, not straight to 'done' — attempting 'done' from any "
            "other status will be refused."
        )
    if t.description:
        parts.append(f"\nDescription:\n{t.description}")
    if t.acceptance_criteria:
        met = set(t.criteria_met)
        parts.append("\nAcceptance Criteria:")
        for c in t.acceptance_criteria:
            parts.append(f"  {'✓' if c in met else '○'} {c}")
        if t.unmet_criteria():
            parts.append(
                "\nEvery criterion above must be marked met via mark_criterion_met "
                "(only once you've actually verified it) before update_task_status "
                "or log_progress can move this task to 'done' — the tool call will "
                "be refused otherwise."
            )
    if t.steps:
        parts.append("\nSteps:")
        for s in t.steps:
            icon = "✓" if s.status.value == "done" else "○" if s.status.value == "draft" else "●"
            parts.append(f"  {icon} {s.title} [{s.status.value}]")
    if t.progress:
        parts.append(f"\nProgress log ({len(t.progress)} entries, most recent last):")
        for p in t.progress[-5:]:
            parts.append(f"  [{p.status.value}] {p.entry}")
    parts.append("\nUse the task tools (create_task, read_task, log_progress, update_task_status, mark_criterion_met, add_step, list_tasks) to manage this task. Log progress after every meaningful action.")
    return "\n".join(parts)


def _build_workspace_prompt(project: Any) -> str:
    """Build a workspace context block for the system prompt."""
    parts = [
        "## Workspace",
        f"Workspace ID: {project.id}",
        f"Name: {project.name}",
    ]
    if project.description:
        parts.append(f"Description: {project.description}")
    if project.repository:
        parts.append(f"Repository: {project.repository}")
    parts.append(
        "\nAny task you create with create_task is created in this "
        "workspace automatically — you don't need to (and can't) put it "
        "in a different one from this session."
    )
    return "\n".join(parts)


def _working_dir_note(working_dir: str | None, project_id: str | None, branch: str,
                      advisory: bool) -> str:
    """Tell an agent in a worktree where it works. The workspace block
    names the repository (the user's own checkout), and without this a
    real model (Qwen Flash, Dec 2026) took that path as its own and
    edited the user's checkout instead of its worktree."""
    if not working_dir or not project_id:
        return ""
    from agent_knots.storage import project_store

    project = project_store().get(project_id)
    repo = getattr(project, "repository", "") if project else ""
    if not repo or Path(repo).resolve() == Path(working_dir).resolve():
        return ""
    own = f" on branch {branch}" if branch and not advisory else ""
    return (
        f"Your working directory is {working_dir}{own}. Run commands and edit files there, "
        f"with paths relative to it. {repo} is the user's own checkout of the repository: "
        "don't cd into it or change anything in it."
    )


def _previous_context(task_id: str | None) -> str:
    """The task's earlier progress, for the prompt's "previous sessions" layer."""
    if not task_id:
        return ""
    from agent_knots.session.features import inject_memory

    return inject_memory(task_id)


def _extract_structured_content_parts(content: Any) -> list[tuple[str, str]]:
    """Flatten list-typed OpenAI-compatible content (e.g. Mistral's native
    /v1 structured thinking/text chunks) into (data_type, text) pairs so
    Strands' streaming accumulator never tries to concatenate a list to str."""
    if isinstance(content, str):
        return [("text", content)] if content else []
    if not isinstance(content, list):
        text = str(content) if content else ""
        return [("text", text)] if text else []

    parts: list[tuple[str, str]] = []
    for item in content:
        if isinstance(item, str):
            if item:
                parts.append(("text", item))
            continue
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "thinking":
            thinking = item.get("thinking")
            if isinstance(thinking, str) and thinking:
                parts.append(("reasoning_content", thinking))
            elif isinstance(thinking, list):
                for sub in thinking:
                    if isinstance(sub, str) and sub:
                        parts.append(("reasoning_content", sub))
                    elif isinstance(sub, dict):
                        text = sub.get("text")
                        if isinstance(text, str) and text:
                            parts.append(("reasoning_content", text))
        else:
            text = item.get("text")
            if isinstance(text, str) and text:
                parts.append(("text", text))
    return parts


def _build_compatible_openai_model(**kwargs: Any) -> Any:
    """Construct a Strands OpenAIModel that safely flattens list-typed
    delta.content / message.content chunks (such as Mistral's native /v1
    reasoning responses) into string reasoning/text deltas."""
    from strands.models.openai import OpenAIModel

    class _CompatibleOpenAIModel(OpenAIModel):
        def _stream_text_content(
            self,
            data_type: str,
            content: Any,
            prev_data_type: str | None,
            deferred: list[tuple[str, str]],
        ) -> tuple[list[Any], str | None]:
            if isinstance(content, str):
                return super()._stream_text_content(data_type, content, prev_data_type, deferred)
            all_chunks: list[Any] = []
            current_type = prev_data_type
            for part_type, text in _extract_structured_content_parts(content):
                effective_type = part_type if data_type == "text" else data_type
                chunks, current_type = super()._stream_text_content(
                    effective_type, text, current_type, deferred
                )
                all_chunks.extend(chunks)
            return all_chunks, current_type

        def _format_non_streaming_response(self, response: Any) -> list[Any]:
            choices = getattr(response, "choices", None) or []
            choice = choices[0] if choices else None
            message = getattr(choice, "message", None)
            content = getattr(message, "content", None)
            if not isinstance(content, list):
                return super()._format_non_streaming_response(response)
            chunks = [self.format_chunk({"chunk_type": "message_start"})]
            reasoning_parts: list[str] = []
            text_parts: list[str] = []
            extra_reasoning = getattr(message, "reasoning_content", None) or getattr(message, "reasoning", None)
            if isinstance(extra_reasoning, str) and extra_reasoning:
                reasoning_parts.append(extra_reasoning)
            for part_type, text in _extract_structured_content_parts(content):
                if part_type == "reasoning_content":
                    reasoning_parts.append(text)
                else:
                    text_parts.append(text)
            if reasoning_parts:
                chunks.append(self.format_chunk({"chunk_type": "content_start", "data_type": "reasoning_content"}))
                chunks.append(self.format_chunk({
                    "chunk_type": "content_delta",
                    "data_type": "reasoning_content",
                    "data": "".join(reasoning_parts),
                }))
                chunks.append(self.format_chunk({"chunk_type": "content_stop", "data_type": "reasoning_content"}))
            if text_parts:
                chunks.append(self.format_chunk({"chunk_type": "content_start", "data_type": "text"}))
                chunks.append(self.format_chunk({
                    "chunk_type": "content_delta",
                    "data_type": "text",
                    "data": "".join(text_parts),
                }))
                chunks.append(self.format_chunk({"chunk_type": "content_stop", "data_type": "text"}))
            for tool_call in getattr(message, "tool_calls", None) or []:
                chunks.append(self.format_chunk({"chunk_type": "content_start", "data_type": "tool", "data": tool_call}))
                chunks.append(self.format_chunk({"chunk_type": "content_delta", "data_type": "tool", "data": tool_call}))
                chunks.append(self.format_chunk({"chunk_type": "content_stop", "data_type": "tool"}))
            chunks.append(self.format_chunk({
                "chunk_type": "message_stop",
                "data": getattr(choice, "finish_reason", None) or "end_turn",
            }))
            if usage := getattr(response, "usage", None):
                chunks.append(self.format_chunk({"chunk_type": "metadata", "data": usage}))
            return chunks

    return _CompatibleOpenAIModel(**kwargs)
