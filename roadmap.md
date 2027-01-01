# Roadmap

## Done

- [x] Memory module — built-in SQLite store with hybrid keyword and
  embedding search, agent tools and hints, provenance and approval flow,
  and a background curator that reviews idle sessions
- [x] Screen redesign — Settings → Appearance (4 themes × 4 palettes ×
  fonts, light/dark/system, every combination contrast-checked),
  Settings split into pages, task list / page / new / edit-with-change-
  markers, several workflows applied per workspace (list + editor), a
  plan-approval card in the lead chat, Agents with a History view
- [x] Conversation-first: a lead agent per workspace (plus a global one)
  is the home screen. It reads, plans and makes tasks, and hands changes
  to subagents; their reports come back into the chat. Survives restarts
- [x] Subagents — `spawn_agent` / `list_agents` / `check_agent` /
  `message_agent` / `stop_agent`, results posted back to the parent, a
  per-session inbox so turns never overlap, up to 4 live children
- [x] Session persistence — sessions, transcripts and model conversations
  in `state.db`; interrupted sessions listed with their transcripts after
  a restart; leads resume
- [x] Tested against a real local model (OpenAI-compatible endpoint): the
  e2e script, the Playwright suite, lead chat, restart/resume,
  concurrency, policies
- [x] Real-provider end-to-end verification: lead chat, planning, task
  creation, a builder agent, review, approval, and local merge completed
  with `mistral-5-0-nano`
- [x] Late context compaction: `LateCompaction` summarises older messages
  near the context limit or after an overflow, preserves the first and
  recent messages, and supports a separate provider in Settings → Runs for
  lead and subagent sessions
- [x] Helper model and cancellation: the Runs settings use **Helper model**
  without changing stored settings. Stop cancels the current turn and
  foreground work. Full session stop also cleans up background tasks and
  tracked shell processes. Event-stream disconnects only unsubscribe
- [x] Context and reliability groundwork: offload/archive and router spikes,
  request limits with nested usage, configurable retries, and opt-in prompt
  caching. `LateCompaction` and current provider selection remain the defaults
- [x] No sudo policy enforced; policies, cost display, spend cap,
  checkpoint/revert, phone push and the MCP section that didn't actually
  do anything were removed or hidden
- [x] CI workflow definition (`.github/workflows/ci.yml`): ruff (all rules
  but long lines, which are still being cleaned up) + pytest, and the
  frontend build + oxlint. Recent pull requests have reported no checks, so
  local verification is required
- [x] Git worktree integration — every writer session gets its own worktree
  under `~/.agent-knots/worktrees`, on a readable branch stored on the task.
  The user's checkout never moves; agents on different tasks never share files
- [x] Worktree cleanup after merge — once a task's work is merged (locally,
  through a pull request `gh` reports merged, or by hand into the base),
  its worktree goes, and its branch too unless Settings → Workspaces says
  otherwise. Local merges tidy up at once; the rest on a 15-minute sweep
  or "Clean up now". Worktrees with uncommitted changes are left alone
- [x] Python rebuild — Replaced Go codebase with Python + Strands Agents SDK
- [x] Vault — AES-256-GCM encrypted credential store with injection templates
- [x] Sessions — Start/stop agents from GUI, TUI, CLI. Multi-turn chat with context
- [x] Web cockpit ("Atelier" redesign) — Vite + React SPA: Lead chat,
  Agents, Tasks (Board/List tabs), Task Detail, Agent Thread, Review,
  Workflows, Settings
- [x] TUI cockpit — Textual: agent list, focus view, tools manager, keyboard shortcuts
- [x] Task system — YAML-backed with progress logs, steps, acceptance criteria
- [x] Kanban board — configurable stages (Workflows screen), all task
  statuses covered (blocked/planned surface as card badges rather than
  vanishing), drag-and-drop between columns, priority indicators
- [x] Agent tools — 12 built-in (editor, shell, calculator, think + 8 task tools)
- [x] Custom tools — User-defined shell command tools, enable/disable per tool
- [x] Workspaces — Multi-project grouping with task/agent filtering, path
  isolation, full CRUD plus archive/unarchive from Settings
- [x] Runtime — In-process. (A subprocess-isolated runtime existed but
  never actually worked — deleted rather than fixed, see the full
  codebase review item below. Real process isolation is a
  container-runtime roadmap item instead.)
- [x] Model providers — MiniMax, OpenAI, Anthropic, Ollama, DeepSeek, custom. Selectable in settings
- [x] Autonomous toggle — Single on/off switch replacing Assume/Relinquish:
  on lets the agent self-direct from its task, off interrupts whatever's
  running and pauses it for back-and-forth without blocking tool use
- [x] Full task workflow — Draft → Open → In Progress → Review → Done, with
  a real review-gate enforced on the Done transition (not just displayed)
- [x] Task editing — Title, description, priority, tags, acceptance
  criteria, and steps are all editable after creation
- [x] Criteria completion UI — Humans can mark acceptance criteria met
  from Task Detail (previously agent-tool-only)
- [x] Agent-task integration — Agents create, read, update, log progress on tasks via tools
- [x] Vault UI — Full web management (unlock, credentials, audit log)
  folded into Settings; previously 100% CLI-only
- [x] Settings — Sticky section nav across usage, providers, tools,
  policies, integrations, vault, workspaces, playground and wastebin
- [x] Finishing a task — approved work reaches the mainline instead of
  stopping on its branch. "Merge into main" or "Open pull request" (via
  the `gh` CLI) on a done task, chosen per workspace, optionally
  automatic on approve. Merging refuses rather than half-finishes: dirty
  tree, nothing to merge, or a conflict each leave the repo untouched
- [x] Playground — One click stands up a real half-built project (a colour
  palette generator, itself built with agent-knots) carrying the genuine
  tasks that built it: 7 done, 1 in review, 3 draft, with real progress
  logs. Offered from the Dashboard empty state and Settings. The tasks
  travel in the repo as `.agent-knots/playground.yaml`
- [x] SSE fan-out — Structured JSON events broadcast to every subscriber
  of a session; multiple browser tabs no longer race for events
- [x] Agent Thread chat UI — Left/right chat bubbles, markdown rendering
  of agent responses, replay scrubber over the session's event history
- [x] Install script — `./install.sh`: installs uv, syncs deps, builds frontend, installs the `agent-knots` command globally
- [x] Playwright e2e tests — browser tests covering full UI flows; the live-agent ones need a model
- [x] Python unit tests — coverage across vault, session, task, web, sandbox, auth, and git
- [x] Task dependencies — Tasks can depend on other tasks; blocked from
  starting (in the UI and via a `POST /api/sessions` pre-flight check)
  until every dependency is done
- [x] Review-gate security fix — Agents can no longer self-approve their
  own review-gated work; only a human-driven web PATCH can pass a task
  through review
- [x] Real interactive terminal — PTY-backed shell (xterm.js over a
  websocket) in Agent Thread's right rail, plus a Command Log tab (every
  shell command with a timestamp) and click-to-preview in the Files tab
- [x] Browser tab — Multi-tab in-panel browser (address bar, open/close
  tabs) replacing the old static Preview placeholder; a URL the agent
  mentions in chat opens automatically in a new tab
- [x] Background process execution — `background=true` on the shell tool
  lets an agent start a dev server or watcher without the tool's timeout
  killing it; tracked per-session and cleaned up when the session ends
- [x] Stop vs Delete — Composer's Stop now cancels only the current turn
  (session stays open); a separate header Delete ends the session
- [x] Accessibility settings — App-wide font size and font family
- [x] Resizable Agent Thread layout — Drag to resize the chat/rail split,
  clamped to 5–95% of the available width
- [x] Fixed mode-gating actually doing nothing — a method-naming
  mismatch with the Strands SDK meant reviewer/security modes never
  actually denied a tool call despite the code looking like they should
- [x] Full codebase review + cleanup pass — dead code removed, real bugs
  fixed (CLI `--assign` silently unassigning, delegate sub-threads never
  getting the event-accumulation fix, tool results always rendering as
  success), `SubprocessRuntime` deleted rather than fixed (see below)
- [x] Task-scoped session branches — a task's git branch is reused across
  resumed sessions instead of one-off per session; auto-stop on
  review/done/abandoned; every stop leaves a wastebin tombstone
- [x] Vault injection for agents — a task's required credentials resolve
  into shell env vars for the agent's tool calls; the raw value never
  enters the agent's own context
- [x] Multi-agent basics — an advisory role (e.g. a read-only reviewer)
  can share a task alongside the main agent. (`delegate_task`, the first
  sub-agent tool, was replaced by `spawn_agent`, above)
- [x] Workspace-scoped agent tasks — a workspace-attached session's
  system prompt tells it which workspace it's in, and `create_task`,
  `read_task`, and `list_tasks` are all confined to that workspace; an
  agent can't create, read, or discover a task in a different one
  (`project` is closed over, not agent-supplied)
- [x] Session history persistence — a stopped session's full event
  transcript is kept in its wastebin tombstone instead of vanishing;
  reopening it from Task Detail's "Past sessions" list replays the whole
  conversation read-only via the same SSE path a live session uses
- [x] Human-readable session names — "sleepy-panda"-style names, unique
  among currently active sessions, shown everywhere an agent appears
  instead of its raw hex id
- [x] Task-level auto-adoption — a session started with no task adopts
  the first task it creates or logs progress on, moving it to
  in_progress the same as a session started with a task from the outset
  (previously only fired from 'open', missing the common case of a
  freshly created task defaulting to 'draft')
- [x] Duplicate-agent prevention — starting a session on a task that
  already has an active writer is refused with a clear error instead of
  two agents silently fighting over the same branch/working tree
- [x] Live Task Detail — polls every 5s so progress an agent writes
  while the page is open shows up without a manual reload; Dashboard
  cards now show a live summary of the agent's most recent action
  instead of just a static "working…"/"paused" word, and the "paused"
  label no longer contradicts an agent that's actively mid-turn
- [x] Review, rebuilt around tasks — lists tasks actually sitting in
  review (not raw git diffs across every workspace, which had no real
  connection to a task's own review status), with per-file or
  all-at-once approve/reject. A task entering review now pauses its
  session instead of stopping it, so rejecting with a reason resumes
  the exact same conversation instead of losing it; approving commits
  and moves the task to done, and only then does the session actually
  stop
- [x] Wastebin performance — history no longer lives inline in the
  small metadata file listed on every poll from three different
  screens; existing large entries self-migrate on first read after
  upgrading (measured: 4.58s → 0.014s for the same list() call)
- [x] Loading spinner — Task Detail and the Tasks Board/List views show
  one on first load instead of nothing, so "still loading" and
  "genuinely empty" no longer look identical
- [x] Structured state storage (Phase 1) — Tasks and projects live in
  SQLite (`state.db`) with indexed columns for common queries and JSON
  blobs for nested fields. Store access goes through
  `storage.task_store()` / `storage.project_store()`.
- [x] Structured state storage (Phase 2) — Wastebin metadata and the
  usage ledger live in `state.db` too (`storage.wastebin_store()`;
  `usage.record` / `summary` / `cost_since`). Session transcripts moved
  into `state.db` too (`session_events`), with legacy
  `<id>.history.json` files still readable.
- [x] Structured state storage (Phase 3) — Settings, stages, roles,
  policies, and MCP server registry live as JSON config blobs in
  `state.db` (`storage.blobs`). Vault stays encrypted on disk.

## Next

- [x] Editing a task's `required_credentials`: task create and update
  requests, the create/edit form, and CLI task commands now edit the field.
  Credential changes are included in notes sent to a working agent
- [x] Context and failover adoption: optional context offload/archive and
  named-provider failover are wired into sessions, off by default. Resume
  keeps the archive retrievable, and router context windows are validated
  before task or branch changes. See `docs/strands-features.md`
- [x] Scheduler + routines — user-configurable routines (a news digest, a
  repo check) on cron, one-shot or git-poll triggers, with optional shell
  command + configurable agent permissions (`none`, `read_only`, `worktree`,
  or custom tool allowlist) and results delivered to a lead, memory, or both.
  Includes a top-level **Routines** view, live cron validation, manual
  `Run now`, run history, and `agent-knots routine` CLI
- [x] Workflow stage gates & auto-dispatch queue — per-stage entry rules
  (criteria met, deps done, branch up to date, clean worktree, test command
  passes) enforced strictly for agents with a logged human Force-move
  override; on-enter actions beyond starting a role (Notify Lead chat, run
  shell command, or trigger a scheduled routine); plus opt-in workspace
  auto-pickup (`auto_assign` + `max_concurrent` capacity) that automatically
  drains `Open` tasks marked **"Good to go"** (`auto_dispatch`) in priority
  and FIFO order while freeing slots as tasks move into Review/Done
- [x] Container runtime — Podman/Docker execution-sandbox isolation
  (`ContainerRuntime` in `session/runtime.py` + `src/agent_knots/container/`).
  Strands orchestrator, API keys, and `state.db` stay on the host while
  `shell`, background processes, custom tools, and Agent Thread's PTY
  Terminal run inside a hardened per-session container (`--cap-drop=ALL`,
  `no-new-privileges`, host UID/GID, CPU/memory/PIDs caps, linked git
  worktree support). Includes content-hashed built-in polyglot
  `Dockerfile.sandbox` + auto-detected repo `.agent-knots/Dockerfile`,
  three network modes (`isolated` internal bridge with zero outbound internet
  + working localhost preview, `bridge`, `none`), dynamic loopback TCP
  port forwarding (`POST /api/agent/{id}/preview-port` + Browser tab
  auto-rewrite), Lead container-setup tools (`inspect_container_setup`,
  `configure_workspace_container`), and Settings → Containers UI
- [ ] Concurrent multi-writer collaboration — more than one agent actively
  editing the same task/branch at once, with conflict/result merging.
  Today only one writer session per task is active at a time (see
  "Duplicate-agent prevention" above); writers on different tasks each
  have their own worktree
- [x] Syntax-highlighted diffs & two-part Review workbench — Review screen
  pairs a top overview (KPI stats + filterable collapsible queue) with a
  GitHub-style diff workbench supporting Unified and Split (side-by-side)
  views, inline unchanged-context expansion, full-file toggle, language
  syntax highlighting, and a Helper-model **✦ Explain** guided walkthrough
  rail with clickable diff-line highlights, risk checks, and follow-up Q&A
- [ ] MCP servers — the registry exists but isn't wired into sessions;
  hidden in Settings until it is
- [ ] Provider expansion — More direct LLM provider integrations
- [ ] Mobile-responsive layout — Full mobile support for the web cockpit
- [ ] Zero-clone installer — `curl <url>/install.sh | bash` without a
  manual `git clone` first (the script would self-clone); Windows support
