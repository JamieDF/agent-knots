# Architecture

This document describes agent-knots's design at a level intended for
contributors and curious users. For the high-level "what does it do" see the
[README](../README.md).

## Goals

agent-knots is built around five goals. Each architectural decision should
serve at least one of these:

1. **You always own the session.** No dead-end states. Control transfers
   both ways, at any moment (the autonomous toggle).
2. **Model-agnostic.** One abstraction layer over OpenAI-compatible APIs,
   Ollama, MiniMax, GLM, Anthropic, anything else — via LiteLLM/OpenAI
   clients under the Strands Agents SDK.
3. **Local-first.** Everything lives on disk under `~/.agent-knots/`. No
   required cloud sync.
4. **Multi-agent from day one.** A lead you talk to, subagents it starts
   and supervises, concurrent sessions, and advisory roles sharing a task
   are all first-class concepts.
5. **State is outside the agent.** Tasks, progress, credentials, projects —
   all persistent structured objects, never just chat scrollback.

## High-level diagram

```
┌─ agent-knots ────────────────────────────────────────────┐
│                                                            │
│   Web UI (React SPA)    TUI (Textual)                     │
│       ↕ REST + SSE         ↕ asyncio.Queue                │
│   ┌──────────────────────────────────────────────────┐   │
│   │         FastAPI web server                         │   │
│   │  Token auth, SSE streaming, REST API               │   │
│   └────────────────┬─────────────────────────────────┘   │
│                     │                                      │
│   ┌─────────────────▼─────────────────────────────────┐   │
│   │     SessionManager                                  │   │
│   │  Lead · subagents · worktree per writer · persistence │   │
│   │  ┌──────────────────────────────────────────────┐  │   │
│   │  │  Strands Agent (MiniMax/OpenAI/Anthropic/...)  │  │   │
│   │  │  Tools: editor, shell, calculator, think,      │  │   │
│   │  │         8 task tools, custom tools              │  │   │
│   │  │  Sandbox: cwd isolation + path traversal guard │  │   │
│   │  └──────────────────────────────────────────────┘  │   │
│   └──────────────────────────────────────────────────┘   │
└────────────────────────────────────────────────────────────┘
```

## Package layout

```
agent-knots/
├── frontend/                     # Vite + React SPA (web cockpit, "Atelier")
│   └── src/
│       ├── views/                 # LeadChat (/), Dashboard (/agents), Tasks (Board+List),
│       │                          # TaskDetail, AgentThread, Review, Workflows, Settings
│       ├── components/            # Topbar, TaskDialog, WorkspaceDialog/Switcher,
│       │                          # NewSessionDialog, Markdown, primitives/, ...
│       └── lib/                   # API client, SSE client, workspace context
├── src/agent_knots/
│   ├── cli/                       # Typer CLI entry point + commands
│   │   └── main.py
│   ├── cockpit/
│   │   ├── tui/                   # Textual TUI (overview, focus, tools)
│   │   └── web/                   # FastAPI server (auth, SSE, REST, SPA shell)
│   ├── session/
│   │   ├── manager.py             # SessionManager, Session, system prompt assembly
│   │   ├── runtime.py             # SessionRuntime, InProcessRuntime
│   │   ├── lead.py                # Lead agent: prompt, tool allowlist, read-only tools
│   │   ├── subagents.py           # spawn_agent / list / check / message / stop tools
│   │   ├── persist.py             # SessionRecorder, transcripts, restart recovery
│   │   └── features.py            # memory injection, steering
│   ├── task/                      # Task model, SQLite store, Strands tools for agents
│   ├── project/                   # Workspace model + SQLite store
│   ├── memory/                    # Memory store, curator, search, hints, provenance
│   ├── knowledge/                 # Knowledge source ingestion, chunking, search
│   ├── storage/                   # state.db schema and store factories
│   ├── vault/                     # AES-256-GCM crypto + file store
│   ├── tools/                     # Tool registry, defaults, custom tools
│   ├── workflows/                 # Board stage config + agent role config (incl. advisory roles)
│   ├── policies/                  # Config toggles for the Settings screen
│   ├── config.py                  # Data-directory paths (AGENT_KNOTS_HOME + workspaces root)
│   ├── settings.py                # Global settings (SQLite config blob)
│   ├── provider.py                # Model provider resolution (CLI/env/settings)
│   ├── isolation.py               # WorkspaceSandbox — cwd confinement config
│   ├── sandbox_tools.py           # Sandboxed shell/editor tools
│   ├── review_checks.py           # run_check: reviewers run tests without changing the work
│   ├── intervention.py            # Read-only tool gating for reviewer/security modes
│   ├── hooks.py                   # Token tracking + auto progress logging
│   ├── events.py                  # Event/EventType/ToolCall wire types
│   ├── gitutil.py                 # Clone/push, branch names, worktrees, diffs, merge
│   ├── names.py                   # Human-readable session names ("sleepy-panda")
│   ├── wastebin.py                # Ended-session records + retention (history in state.db)
│   ├── mcp_servers.py             # MCP server registry (config-only, hidden in the UI)
│   └── usage.py                   # Token/cost usage ledger (SQLite)
├── tests/                         # Python unit tests
├── docs/                          # Architecture, quickstart, next steps, Strands review
└── pyproject.toml
```

Everything under `src/agent_knots/` is importable Python; there's no
public/internal split like the old Go module had. The CLI (`agent-knots`),
web server, and TUI are all thin front ends over the same `SessionManager`.

## Core abstractions

### SessionManager / SessionRuntime

`SessionManager` (`session/manager.py`) owns the set of active `Session`
objects and is the single thing the CLI, TUI, and web server all talk to.
Starting a session resolves the model provider, assembles the system prompt
(mode + task + workspace context), builds a Strands `Agent` with the tool
set and a `ModeInterventionHandler`, and assigns a human-readable name
(`names.py` — "sleepy-panda"-style, unique among currently active
sessions) that stands in for the raw session id everywhere the UI shows
an agent.

`SessionRuntime` (`session/runtime.py`) has one implementation:

- **`InProcessRuntime`** runs the agent in a background `asyncio` task on
  the same process — fast, no isolation. `start()` kicks off the agent's
  first turn (via `SessionManager._run_agent`) whenever a task description
  or prompt is present; a session created with neither just sits idle
  until `send()`.

A second implementation, `SubprocessRuntime`, existed here — it spawned a
child process (`session/worker.py`) that ran the agent loop and streamed
JSONL events back over stdin/stdout, selected per workspace/session when
isolation mattered more than startup latency. It was removed rather than
fixed: its event-forwarding path referenced `session._events`, an
attribute removed when the SSE fan-out fix replaced the single queue with
`_subscribers`/`_history`/`_broadcast()`, so it raised `AttributeError` on
the first event any subprocess-runtime session tried to emit — uncaught
by any test since the default runtime is `inprocess`. Its own event-chunk
parser had also independently drifted from the fixed one in
`manager.py`.
`set_runtime_type()`/`create_runtime()` silently fall back to
`InProcessRuntime` for any unrecognized runtime value now (including a
pre-existing `"subprocess"` saved in a settings/project file from before
the removal), so an existing install doesn't break on upgrade.

The abstraction is still worth keeping as a real interface (rather than
inlining `InProcessRuntime` directly into `SessionManager`) specifically
so a *real* isolated runtime — container-backed, most likely, see the
roadmap — can be added later without changing `SessionManager`'s own
code, only `create_runtime()`.

`SessionManager.start()` resolves which one to use via `create_runtime()`
for both paths — there's no special-casing of either runtime type.
`InProcessRuntime` used to be dead code, with the in-process path
bypassing the `SessionRuntime` abstraction entirely; that asymmetry is
fixed now.

**Why this matters:** the orchestrator — cockpit, task system, vault
integration — talks to sessions through this interface regardless of
which runtime is backing them. Adding a new runtime (e.g. a container-based
one, see [Roadmap](../roadmap.md)) means implementing `SessionRuntime`; nothing
else changes.

### Models and context

Each session has a main model from its resolved provider. Lead and subagent
sessions are independent, so they can use different main models. A subagent
has its own task, tools, conversation, and usually its own branch and
worktree.

`LateCompaction` (`session/context.py`) summarises older messages when a
conversation approaches the configured context threshold or the provider
reports an overflow. It preserves the first message and the configured
number of recent messages. Settings → Runs calls the optional separate
provider **Helper model**. The stored `compaction_provider` setting selects
that provider, and an empty selection uses the session's main model. The
manager is built for every session, including leads and subagents.

Two experiments are opt-in and off by default. `context_offload` instead uses
the SDK `ContextManager` with a caller-scoped durable archive that survives
resume. `failover_provider` adds one named fallback through `ModelRouter`, with
one switch and matching context-window validation before task or branch
changes. Direct structured-output calls stay on the primary; normal
invocations can fail over.

Memory curation and task summaries use the Settings → Memory curator provider
through direct HTTP calls. Knowledge document summaries use Settings →
Knowledge and fall back to the curator provider. These custom calls do not
use Strands `aux_model`, and `SessionManager.start()` does not currently pass
`aux_model` to `Agent`.

**Helper model** is the current term for this kind of support model.
Compaction uses that name now. Using one selection across compaction, memory,
and knowledge is proposed follow-up. The current selectors remain separate.
See [strands-features.md](strands-features.md) for the API limits and proposed
adoption order.

### Persistence and restart recovery

Every session is recorded in `state.db` as it runs (`session/persist.py`,
schema version 5):

- `sessions`: one row per session (name, role, task, workspace, branch,
  worktree, parent, state), updated on every state change;
- `session_events`: the transcript, every broadcast event in order;
- `session_messages`: the model-facing conversation (`agent.messages`),
  saved after each turn. Bytes (image or document blocks) are stored
  base64-encoded so they come back as bytes.

Writes go through a `SessionRecorder`: a background thread with its own
connection that batches inserts, so an agent streaming thousands of
events never waits on SQLite.

On startup (`cli/main.py::_recover_interrupted_sessions`), any row still
marked live whose process is gone was cut off by a crash or restart. An
ordinary session is ended with `ended_reason: interrupted` and gets a
history entry, transcript included. A lead is made *dormant* instead,
so the next request for that workspace's lead resumes it (see below).

### Lead agent

The lead (`session/lead.py`) is the agent the user talks to: one per
workspace, plus a global one with no workspace. It is an ordinary
session with `role="lead"`, `advisory=True` (it works in the workspace
folder but never branches or edits there) and an allowlist
(`LEAD_ALLOWED_TOOLS`): read-only looking around (`read_file`,
`list_dir`, `git_log`, `list_workspaces`), task tools, the subagent
tools, and `ask_user`. Anything that changes files goes to a subagent.

`get_or_start_lead(project_id)` returns the running lead, resumes a
dormant one (same id, its saved conversation and transcript, plus a
"restarted" marker), or starts a fresh one. It backs `POST /api/lead`;
`GET /api/leads` lists running and dormant leads. Messages go through
`POST /api/lead/{id}/message`, which queues while the lead is busy
rather than starting a second turn.

### Subagents

Top-level sessions get five tools (`session/subagents.py`):
`spawn_agent`, `list_agents`, `check_agent`, `message_agent` and
`stop_agent`. A child inherits the parent's workspace (or the one named
by the global lead), gets its own worktree and branch, and records
`parent_id`. Children can't spawn their own (one level deep), and a
parent can have at most `MAX_LIVE_CHILDREN` (4) live at once.

`spawn_agent` can wait for the child's first turn or return at once.
Either way, when a child's turn ends its result (state, task status,
criteria met, files and commits, branch, and its reply, or its last
progress entry if it was paused before replying) is posted into the
parent's conversation via `SessionManager.deliver()`. So is a question
it asks with `ask_user`. Nothing polls.

**Turns never overlap.** Each session has an inbox. `deliver()` starts
a turn if the session is idle and otherwise queues the message.
`_after_turn()` then sends the next run of queued messages from one
source (your messages are never merged into an agent report, or the
other way round). A `_starting` counter, reserved synchronously, and a
per-session `_send_lock` close the gap between deciding to send and the
turn actually starting. `send()` waits for a running turn but never
cancels it; the web send route, the Autonomous resume and review
feedback all go through `deliver()`.

### Vault

Stores credentials encrypted at rest (`vault/crypto.py`, `vault/store.py`,
ported from the original Go implementation). AES-256-GCM encryption, keys
derived via argon2id. Task create and update requests, the task form, and CLI
task commands edit `required_credentials`. Workspace and playground manifest
imports can also populate the field through `task_from_dict`. Sessions render
env-mode injection templates into shell environment variables for credentials
on those tasks, which keeps raw values out of the agent's context. Other
template types are stored metadata. Every use is recorded to an append-only
audit log.

### Task

A persistent work record with structured progress logs
(`task/models.py`, `task/store.py`, SQLite-backed in `~/.agent-knots/state.db`).
Agents call task tools
(`log_progress`, `update_task_status`, `mark_criterion_met`, `add_step`,
...) after meaningful actions. `session/features.py` also injects recent
progress from earlier sessions on the same task into the system prompt
(`inject_memory`), so a new session picks up where the last one left off.

If a session belongs to a workspace, `create_task`/`read_task`/
`list_tasks` are swapped for versions bound to that workspace
(`task/tools.py::make_session_aware_task_tools`) — `project` is closed
over rather than an agent-facing parameter, so the agent can't create a
task outside its own workspace, list tasks from another one, or use
`read_task` to confirm a task in another workspace even exists (it
returns the same "not found" either way). A session started with no
task also adopts the first one it creates or logs progress on
(`SessionManager.maybe_adopt_task`), moving it to `in_progress` the same
as a session started with a task from the outset.

**Acceptance criteria are enforced, not advisory.** `Task.criteria_met`
tracks which acceptance criteria have been explicitly marked satisfied via
`mark_criterion_met`. `TaskStore._validate_transition` refuses to move a
task to `done` (via either `set_status` or a status-carrying
`log_progress` call) until every criterion is in that list. The steering
hook's keyword-match against tool output is advisory only — it suggests a
criterion might be met, it never marks one itself — so a fuzzy match can't
quietly satisfy the gate.

### Memory and knowledge

Memory is built in (`memory/`). Agents write with `remember` and read with
`search_memory` and `recall_memory`. Search combines SQLite FTS5 keywords
with embeddings and reciprocal rank fusion, weighted by confidence, pins,
and workspace. Agents receive short hints rather than whole records. A
background curator reviews idle sessions, and provenance tracks whether a
memory came from the user or an unchecked agent note.

Knowledge bases (`knowledge/`) hold documents from folders, workspace
repos, crawled web pages, and uploads. Documents are split into chunks and
attached globally, to a workspace, to a workflow role, or to the lead.
Agents get related-document hints and the `list_kb`, `search_kb`, `read_kb`,
and `add_to_kb` tools. Agent-contributed notes wait for approval by default.

### Project

A workspace record (`project/models.py`, `project/store.py`) bundling one
or more repos with project-level settings and a task namespace. Tasks and
projects persist in `state.db`.

A workspace-attached session's system prompt includes a `## Workspace`
block (`SessionManager._build_workspace_context`) naming the workspace,
its description, and repository — without this, a session had no way to
know which workspace it was in at all beyond whatever it could infer
from files already sitting in its own working directory.

A session can also start with no task and no workspace. These scratch
sessions get a per-session working directory and no git branch, and the UI
reports "No repo attached." Starting a session for a task uses that task's
workspace when the request does not name one.

### Managed workspaces

A workspace is **managed** when agent-knots created its directory and
therefore owns it, rather than pointing at a folder the user already
had. Managed workspaces live under `config.workspaces_root()` —
`~/agent-knots/workspaces/` by default, named after the repo, and
deliberately the one path in `config.py` that sits *outside*
`~/.agent-knots/`. Everything else there is internal state nobody opens
by hand; this holds the user's code, so it goes somewhere visible.

Creating one provisions the directory before the workspace record
exists — clone the given URL or local path (`gitutil.clone_into`), or
`mkdir` an empty folder if none was given — so a failed clone leaves
neither a stray directory nor a project pointing at a broken one.

The point is that an agent no longer edits the checkout you have open
in your editor. It also means agents start from a clean tree: branching
in a shared checkout carries your uncommitted changes onto the session
branch (git's own behaviour, see `ensure_session_branch`), and an agent
can't tell those from its own work.

Cloning from a local path is the fast, offline case, but it leaves
`origin` pointing at that checkout — a later push would go back into
your own repo instead of upstream. So when the source has an origin of
its own, the clone adopts it and the local path is demoted to a `local`
remote.

Two properties on `Project` carry this: `managed` (we own the path) and
`source` (what it was cloned from). Crucially, **`repository` still
means "the directory sessions work in" in both modes** — session cwd
resolution, review, gitutil and the system prompt all read it and none
of them know or care which kind of workspace it is.

Unmanaged workspaces remain fully supported: every workspace created
before this existed is one, and the API still defaults to it so scripts
and the CLI behave exactly as they did. Managed is the default only in
the create-workspace dialog, which is where a *user* meets it.

Approving in Review commits inside the workspace, and nothing leaves the
machine until someone explicitly pushes
(`POST /api/workspaces/{id}/push`).

### Playground

A new install has nothing to look at: no workspace, no tasks, no way to
see what the tool does before committing to setting one up. The
playground (`cockpit/web/routes/playground.py`, `playground.py`) clones
a real half-built demo project as a managed workspace and seeds the
tasks that built it.

Those tasks travel inside the repo, as `.agent-knots/playground.yaml`.
`agent-knots playground export` writes it; workspace creation with
`seed_tasks=true` reads it back. Both sides go through the task store's
own `task_to_dict`/`task_from_dict`, so the manifest can't drift into a
second serialisation of the same model.

Task ids are preserved verbatim on import. That's load-bearing: the
demo's branches use the legacy name scheme (title plus a hash of the
task id, `session_branch_name`), which `task_branch()` falls back to
for a task with no recorded `Task.branch`. So a demo task only lines up
with the branch pushed alongside it if id and title survive unchanged.
`assigned_to` is dropped (it names a session on the machine that built
the demo); `progress` is kept, because the real agent log is what makes
the demo read as genuine.

Deliberately demo-only, not a general "task state travels with the
repo" capability. Tasks are headed for a database, which would rewrite
this format wholesale, and it has exactly one consumer — so it's built
to be thrown away rather than migrated. Seeding is opt-in per request
for a blunter reason: a repo you cloned should not be able to put items
on your board unasked.

### Where the git boundary sits

Goal 3 — local-first, no required cloud sync — decides how much git
workflow belongs here. A workspace with a plain `git init` folder, or no
remote at all, has to be able to finish a task with the work genuinely
in the mainline. So the **complete local loop** is agent-knots': clone →
branch → commit → merge → cleanup.

The ceiling is just as deliberate. Pull requests, review threads,
required approvals, merge queues and protected branches are GitHub's;
there are many forges and agent-knots would rebuild them badly. The one
concession is opening a PR, and that shells out to `gh` rather than
calling an API — no token storage, no OAuth, and no outbound HTTP of
agent-knots' own.

Note the two "reviews" are different moments, not duplication.
agent-knots' Review is **pre-commit and in-flight**, the agent still
alive, rejection resuming the same conversation with feedback. A PR
review is post-push, asynchronous, between people.

`finish_action` (`merge` | `pull_request` | `none`) and `finish_when`
(`manual` | `on_approve`) are per-workspace with a global fallback,
following the `Project.runtime` / `Project.provider` pattern.
`resolve_finish` holds that precedence in one place so the route and the
approve path can't disagree.

The merge deliberately hangs off a **done** task rather than off Review.
Reaching review only pauses the session (see *Pausing vs. stopping*),
and a paused session still holds `_repo_writers` — so since a merge
moves HEAD, offering it beside Approve would be refused every time. The
automatic path hooks `approve_review` *after*
`maybe_pause_or_stop_finished_sessions`, for exactly that reason, and a
failure there is reported without un-doing the approval: the task is
legitimately done whether or not its branch could be merged.

### Worktrees and branches

Every session that writes gets its own git worktree
(`gitutil.ensure_worktree`) at
`~/.agent-knots/worktrees/<repo>-<hash>/<branch-leaf>`, so the user's
checkout never moves and agents on different tasks never share files.
`git worktree prune` runs first, so a worktree folder someone deleted by
hand is recreated rather than reused.

Branch names are readable. A task's branch is `knots/<task-title>`,
chosen once (with `-2`, `-3`... if taken, under a lock) and stored as
`Task.branch`, so every later session on the task resumes the same
branch and worktree. An ad hoc session gets `knots/<agent-name>-<prompt
words>`. Tasks from before `Task.branch` existed keep resolving to their
legacy `knots/<title>-<hash>` names (`gitutil.task_branch`).

If a worktree can't be made, the session falls back to branching in
place. If that fails too, a writer refuses to start rather than run in
the user's checkout. Review, approve and finish all look the worktree up
(`worktree_for_branch`) instead of assuming the main checkout.

Teardown keeps work safe. A worktree is removed only if its branch has
no commits and a clean tree (`remove_worktree_if_empty`,
`delete_branch_if_empty`). Deleting a history entry never removes a
worktree whose branch is protected or which another session still
uses.

### Wastebin

Every `SessionManager.stop()` call, automatic or manual, writes a
history record (`wastebin.py`): task, branch, tokens, `ended_reason`, and
whether the session's working directory was one of the app's own
auto-provisioned ones (only those get cleaned up on delete — a real
repo path never does). A session stops for real once its task reaches
`done` or `abandoned` — see "Pausing vs. stopping" below for `review`,
which no longer stops it. Wastebin entries are individually deletable
and swept by a configurable retention setting; deleting an entry never
force-deletes a branch a newer entry or a still-active session
legitimately references.

Metadata lives in the `wastebin` table (indexed `session_id` / `task_id` /
`stopped_at`). The transcript is *not* in that row: it is the session's
rows in `session_events`, recorded while it ran (see *Persistence*), and
read separately (`WastebinStore.get_history()`, which still falls back
to a legacy `<id>.history.json` file for sessions from before that).
Metadata reads (`list()`/`get()`, polled from Task Detail's Past
Sessions, the Review task list, and the Settings Wastebin card) never
touch it, so they stay cheap however long a transcript is. A real
session can run to tens of thousands of events; parsing that inline on
every poll was once measured at 4.58s for one `list()` call, against
0.014s once split out. `GET /api/agents/history` lists ended sessions,
interrupted ones included.

The persisted history is more than a cleanup record — `GET
/api/agent/{id}` and the SSE events endpoint both fall back to the
matching wastebin entry when `SessionManager.get()` returns nothing
live, replaying `get_history()`'s result (plus a synthetic `ended`
event if one wasn't already broadcast before the tombstone was
written) instead of 404ing. A stopped session can be reopened from
Task Detail's "Past sessions" list and its full transcript reviewed
read-only through the same Agent Thread UI a live session uses.

### Pausing vs. stopping

A task reaching `review` pauses every session working it
(`SessionManager.set_autonomous(session_id, False)` — interrupts the
current turn, switches to `assistant` mode) rather than stopping them.
The session stays alive in `SessionManager._sessions` with its full
thread intact. This is specifically what lets the Review screen's
reject flow (`routes/review.py`) resume the *same* conversation with a
reviewer's feedback — `set_mode(session_id, "agent")` + `deliver()` — 
instead of losing all context and starting a fresh session from
scratch. `done`/`abandoned` still do a real `stop()`, same as always;
Review's approve flow, once every file is committed, moves the task to
`done` itself and lets that trigger the real stop the normal way.

What Review lists is defined by what approve would commit, not by what
`git diff` happens to report. Approve stages with `git add -A`, so
`_git_diff_stat` covers tracked modifications *and* untracked,
non-ignored files (`--exclude-standard`, keeping the two sets exactly
aligned). Without that symmetry the most common agent action —
creating a new file — showed as "no pending changes" while approve
committed it anyway, which quietly breaks the one promise the screen
makes: that you saw what you approved.

Review does not require git. A workspace can be a plain folder — for
writing, research, planning, or a repo nobody initialised — and its
tasks still need reviewing. Every endpoint resolves the repo through
`_task_repo()`, which returns `None` for those, and the flow degrades
to reviewing the task itself: no diffs, nothing to stage, approve and
reject acting on task status alone. The gate is unchanged either way,
because it was always task logic — `set_status` refusing on unmet
acceptance criteria — rather than anything to do with commits. (Before
this, such a task could enter review and never leave: approve and
reject both returned 400, and the UI disabled both buttons because
there were no pending files.)

### Advisory roles

Besides subagents (above), a `Role` (`workflows/models.py`) can be marked `advisory`,
meaning it shares an existing task's session rather than starting its
own: a read-only reviewer role, for instance, runs alongside the task's
main writer session with a restricted tool allowlist
(`Session.allowed_tools`) rather than write access.

An advisory session has no shell or editor, but it can run checks such as
the test suite with `run_check` (`review_checks.py`). The command runs in
the shared tree itself, so the project's own virtualenv and node_modules
work. Before it runs, every file git doesn't ignore that differs from HEAD
is copied aside. Afterwards, anything the command changed outside ignored
files is put back: changed or removed work is restored, clean tracked
files are checked out again, and new files are removed. Caches and build
output (ignored files) stay. `run_check` refuses while the writer session
is mid-turn, so it can't undo an edit made at the same time. HEAD, refs,
the index, and the exec bit are restored too, so a command that commits or
switches branch doesn't move the writer's checkout.

### WorkspaceSandbox

Per-session isolation (`isolation.py`, `sandbox_tools.py`). Rather than a
container boundary, each session gets a `WorkspaceSandbox` that:

- confines the **editor** tool to the workspace root via real path
  resolution (traversal, including symlink escapes, is rejected);
- gives the **shell** tool a default `cwd`, a CPU-time resource limit, and
  full process-group cleanup on timeout via `sandbox_tools.run_confined`
  — **not** command-level path confinement, since that's not achievable
  for an arbitrary `shell=True` string without real OS-level sandboxing.
  There used to also be an `RLIMIT_AS` (virtual address space) memory
  cap, removed after it turned out to be the wrong lever entirely:
  modern runtimes like Node/V8 reserve several GB of *virtual* address
  space upfront regardless of actual memory used, so any cap small
  enough to matter made every `npm`/`vite`/`node` command an agent tried
  crash immediately with an OOM error, real memory pressure or not;
- lets the shell tool start a command with `background=true` for
  anything meant to outlive the tool call (dev servers, watchers) — see
  "Background processes" above;
- truncates shell output past `max_output` and rejects editor writes past
  `max_file_size`, both configurable on `WorkspaceSandbox`.

Full container-based isolation (podman/Docker) is a roadmap item, not yet
implemented.

### Tool registry

`tools/registry.py` tracks built-in tools (editor, shell, calculator,
think, plus 8 task tools) and user-defined custom shell-command tools
persisted to `~/.agent-knots/tools.yaml`. Each session's `Agent` is built
from whichever tools are currently enabled.

### Mode

A short label (`agent`, `assistant`, `reviewer`, `security`) that selects a
canned system-prompt fragment, assembled in
`session/manager.py::_build_system_prompt`. Unlike the original Go design,
which loaded per-mode system prompts from markdown files via a Pi
extension, modes are inline string fragments in `manager.py` — no external
files are read. Mode swapping at runtime (assume/relinquish) is
implemented via `intervention.py`'s `ModeInterventionHandler`, which gates
tool execution rather than swapping the system prompt mid-session.

## Data flow

### Starting a session

```
User runs: agent-knots session start --task T-001 --prompt "..."
                │
                ▼
CLI resolves the model provider (CLI flags → AGENT_KNOTS_* env vars →
  settings in state.db) and calls SessionManager.start()
                │
                ▼
SessionManager:
  - loads task T-001 (if given) for context injection
  - assembles the system prompt (mode fragment + task context)
  - builds the tool set from ToolRegistry
  - wraps tools with sandboxed shell/editor if a workspace is set
  - registers hooks (token tracking, auto progress logging, steering)
  - constructs the Strands Agent with a ModeInterventionHandler
  - hands off to InProcessRuntime
                │
                ▼
Events stream from the runtime as an asyncio.Queue (TUI) or are broadcast
over SSE (web) as structured JSON — `events.py::serialize_event()`, not
pre-rendered HTML (that coupling was removed as part of the Atelier
frontend rewrite; the frontend now owns all event rendering):
  - message / thinking events
  - tool_call / tool_result events
  - auto_log events (auto-logged by hooks)
  - steer events (steering-hook nudges)
  - delegate events (subagent started or reported — carries its id and task)
  - blocker events (agent flagged something needing human input)
  - user / state_change / ended events (session lifecycle)
  - error events (agent-loop exceptions)
                │
                ▼
Agent calls task tools (log_progress, update_task_status, ...) as it works.
Session ends on completion, error, or explicit stop.
```

### Autonomous toggle

`SessionManager.set_autonomous(session_id, on)` (`POST /api/agent/{id}/
autonomous`) is the web UI's single on/off switch for a task-attached
session, replacing the older separate Assume/Relinquish actions:

- **Off** — interrupts whatever's currently running (`interrupt()`) and
  sets `mode = "assistant"`, so the session stops self-continuing the
  task until switched back on. Tool calls still work in this mode — see
  below, this is *not* the same thing as the reviewer/security read-only
  gate.
- **On** — sets `mode = "agent"` and, if the session has a `task_id`,
  sends a "resume working on the task" nudge via `deliver()` so it actually
  picks the task back up rather than just flipping a label.

`SessionManager.set_mode()` is the lower-level primitive underneath this
(still directly reachable via `POST /api/agent/{id}/assume`/`relinquish`
for a raw mode flip with no interrupt/resume behavior) — it just sets
`session.mode`. It does **not** gate tool calls for `agent`/`assistant`;
only `ModeInterventionHandler` (`intervention.py`) does that, and only
for `reviewer`/`security` modes (CLI-only, not exposed in the web UI).
An earlier version of this doc — and an earlier version of the code —
had `assistant` mode denying every tool call via the same handler; that
turned out not to be the wanted behavior (a paused session should still
be able to act on what you tell it, just not keep self-directing on its
own), and the handler was also just plain broken for anything it
tried to gate.

### Interrupt vs stop

Two different ways to end an agent's current activity, easy to conflate:

- **`SessionManager.interrupt()`** (`POST /api/agent/{id}/interrupt`)
  cancels only the currently-running turn. `Session.cancel(end_session=False)`
  signals the SDK stream and foreground built-in, custom, and review commands.
  It also releases pending questions as cancelled. Cooperative cleanup gets
  one second before the asyncio task is forced to stop. The cancellation
  handler broadcasts `STATE_CHANGE` instead of `ENDED`. The session stays in
  `SessionManager._sessions`; a follow-up `send()` starts a new turn on the
  same conversation. This is what the Agent Thread composer's "■ Stop"
  button calls, and it only appears while the agent is actually running.
- **`SessionManager.stop()`** (`DELETE /api/agent/{id}`) ends the session
  for good — pops it out of `_sessions`, cancels with `end_session=True`
  (broadcasts `ENDED`), cancels SDK background tasks, and kills tracked
  background shell processes (see below). This is the header "✕ Delete"
  button.

Closing an event stream only removes that subscriber. It does not cancel the
session or other subscribers, so other tabs and later reconnects keep working.

### Background processes

`sandbox_tools.run_background()` (used by the sandboxed shell tool's
`background=true` argument) starts a command detached — via `os.setsid()`
and no `Popen.wait()`/timeout — for anything meant to outlive a single
tool call (dev servers, watchers). Its pid is appended to a
`background_pids` list that's handed to both the shell-tool closure and
the owning `Session` (`_background_pids`) at construction time, so
`SessionManager.stop()` can kill (`kill_background_process()`, which also
reaps the pid to avoid a zombie) every background process a session
started when the session itself ends. `interrupt()` does *not* touch
these — they're explicitly meant to survive a single-turn cancellation,
only the session's own teardown cleans them up.

## Security model

### Threat model

agent-knots is a personal tool. The user is the operator, the agent is the
assistant. Threats:

1. **Credential leakage.** A bug or LLM hallucination causes a credential
   to appear in logs, transcripts, or agent-visible output.
2. **Destructive actions.** The agent runs something destructive outside
   its intended workspace.
3. **Cross-project contamination.** Credentials or settings from one
   project leak into another.
4. **Vault compromise.** An attacker with file-system access recovers the
   vault contents.

### Mitigations

1. **Credential leakage:** vault injection templates keep raw values out of
   the agent's context; values are only exposed to the shell command they're
   injected into.
2. **Destructive actions:** `WorkspaceSandbox` confines editor tools to the
   session's workspace directory and rejects path traversal. Shell tools get
   a confined cwd and resource limits, and each writer works in its own
   worktree rather than the user's checkout. With the "No sudo" policy on, any shell command using
   `sudo` is refused (`sandbox_tools._policy_refusal`), checked on every
   call. Full container isolation is planned but not yet built.
3. **Cross-project contamination:** projects are separate records in
   `state.db` with their own task namespace; nothing shares state across
   them implicitly.
4. **Vault compromise:** AES-256-GCM with argon2id-derived keys, per-entry
   keys (compromise of one entry doesn't expose the master), passphrase
   never persisted.

### Audit

The vault's audit log is append-only. Every credential use is recorded with
timestamp, credential, template, caller, and success.

## Concurrency

agent-knots is designed for concurrent agents:

- **Multiple sessions run independently**, each owning its own
  in-process `asyncio` task, and each writer in its own worktree.
- **One turn at a time per session.** Messages that arrive while a
  session is busy (yours, a subagent's report, a parent's instruction)
  queue in its inbox and run as the next turn (see *Subagents*).
- **The web server is async** (FastAPI + `asyncio`); each connected
  browser tab gets its own SSE subscriber queue via `Session.subscribe()`,
  fanned out from a shared per-session event history/broadcast
  (`Session._broadcast()`) — fixed from an earlier single-queue design
  where a second tab watching the same agent would race the first for
  events and silently lose some.
- **The TUI polls an `asyncio.Queue`** per focused session.

The orchestrator is single-process today — every session's runtime lives
in the same Python process. Real process-level isolation (and the
multi-process fan-out it would enable, e.g. a daemon coordinating
multiple hosts) is out of scope until the container runtime on the
roadmap lands.

## Extensibility

### Custom tools

Add a user-defined shell-command tool via the Settings page or
`ToolRegistry`; it's persisted to `~/.agent-knots/tools.yaml` and wrapped
as a Strands tool the next time a session starts.

### Custom runtimes

Implement `SessionRuntime` (`session/runtime.py`) and wire it into
`session/runtime.py::create_runtime`. See the roadmap for the planned
container-backed runtime.

### Model providers

Anything OpenAI-compatible works out of the box via `provider.py`.
MiniMax, OpenAI, Anthropic, Ollama, and DeepSeek are all just base-URL +
API-key combinations (`frontend/src/lib/providerPresets.ts` lists the
presets); no per-provider code is needed unless you want a non-OpenAI-
compatible SDK.

## What's not in scope (yet)

- Container-based isolation (planned — see [roadmap](../roadmap.md))
- Multi-user support (single user, local install)
- Cloud sync (local only)
- Distributed / multi-host orchestration

## Future work

See [`roadmap.md`](../roadmap.md) at the repo root for what's done and
what's next, and [`next-steps.md`](next-steps.md) for recommendations from
the recent cockpit evaluation.
