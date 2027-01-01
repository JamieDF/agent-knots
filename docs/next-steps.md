# Next steps

Recommendations from the cockpit evaluation, PR #31, and the Strands SDK
review.

## Recommended order

1. **MCP servers** (wire the existing MCP registry into sessions) or
   **concurrent multi-writer collaboration**.

See [strands-features.md](strands-features.md) for current behavior, API
details, and security constraints.

## Mistral Nano

[Mistral 5 Nano](https://docs.mistral.ai/models/mistral-5-nano) completed the
real-provider workflow with `mistral-5-0-nano`. It remains a candidate for
wider Helper model evaluation. It is in Public Preview and supports
function calling, structured outputs, and a 1M-token context window. Its API
model IDs are `mistral-5-nano` and `mistral-5-0-nano`. Use `mistral-5-0-nano`
to pin the major and minor version.

For the current OpenAI-compatible provider path, use these settings:

- **Base URL:** `https://api.mistral.ai/openai/v1`
- **Model ID:** `mistral-5-0-nano`
- **Context size:** `1000000` tokens. Mistral reports this as
  `max_context_length`. Agent Knots reads this value through its native
  model-list fallback. You can also set it explicitly in the Models settings.
- **API key:** a Mistral API key with access to this model

The [OpenAI-compatible endpoint](https://docs.mistral.ai/inference/conversations/chat-completion)
is also in Public Preview. Recheck streaming, tool calls, structured outputs,
and error responses after configuration changes. Preview models and endpoints
can change silently.

## Terminology

**Helper model** is the term for an optional model that handles support work
such as compaction, memory curation, task summaries, knowledge summaries,
and Review **✦ Explain** walkthroughs/Q&A.
The Runs settings select it (`compaction_provider`), and Memory, Knowledge,
and Review Explain fall back to it automatically unless a dedicated override
is set. A helper model supports a session. A subagent is a separate worker
session.

## Completed in the docs and install pass

- Docs and examples were checked against the current CLI and architecture.
- A clean worktree install completed successfully. The global command uses
  versions constrained from `uv.lock`, prints `agent-knots launch`, and
  serves the web UI successfully.
- Package audits and compatible updates are recorded in
  [package-audit.md](package-audit.md).
- The Strands API review and proposed adoption order are recorded in
  [strands-features.md](strands-features.md).

## Completed in the Helper model and cancellation pass

- The Runs settings now use **Helper model**. Existing `compaction_provider`
  settings still work.
- Stop cancels the current turn and leaves the session usable. Foreground
  commands and pending questions are cancelled too.
- Full session stop also cleans up SDK background tasks and tracked shell
  processes.
- Closing an event stream removes only that subscriber. It does not stop the
  session.

## Completed in the credentials, context, and reliability pass

- Tasks edit `required_credentials` through the API, create/edit form, and CLI.
  Credential edits are included in notes sent to a working agent.
- Optional context offload truncates large tool results, archives the originals
  on disk, and summarises late. It is off by default, and its caller-scoped
  archive remains retrievable after a session resumes.
- Optional failover uses one named backup provider and one switch. It is off by
  default and validates matching context windows before task or branch changes.
  Direct structured-output calls stay on the primary; normal invocations can
  fail over. A failed stream can still show part of one answer followed by the
  replacement answer.
- Runs settings now have turn, total-token, and output-token limits. Zero
  means unlimited. Subagents share the request budget and usage report.
- Retry attempts, delays, and jitter are configurable. Each session gets its
  own retry state. Retry waits appear in chat. Connection failures stop after
  two quick retries. Compaction summaries also retry transient failures.
- Prompt caching is opt-in. It uses a stable session key and optional
  retention. Provider support varies. Explicit retention is ignored for
  Mistral. Cache hits are best-effort, not guaranteed.

## Completed in the Chat-first, Helper model, and provider-first pass

- **Chat first, attach later:** Agents now has a one-click **Quick chat**
  button to open a lightweight scratch session. Live sessions without a task
  can attach existing or newly created task metadata (`POST /api/agent/{id}/attach`)
  without moving their bound working directory, or hand off recent context into
  a new workspace/worktree session (`POST /api/agent/{id}/handoff`) when repo
  edits are needed.
- **Helper model unification:** Memory curation, task summaries, and knowledge
  document summaries now fall back to the Settings → Runs **Helper model**
  (`compaction_provider`) when no dedicated override is selected.
- **Provider-first setup & split routing:** Setup Wizard and `+ Add provider`
  use a 2-step provider-first flow with live `/models` discovery, provider
  logos, keyless local endpoints, per-role model overrides, and Mistral list
  content normalization.
- **Lead session switching:** Lead Chat exposes a direct **+ New chat** button
  and resumable **History** switching without destroying earlier conversations.

## Completed in the Scheduler + routines pass

- **Triggers:** Cron (5-field standard expressions with live validation & next-run
  preview), one-shot (`once`, auto-disables after running), and `git_poll`
  (watches a workspace branch locally or via `git ls-remote origin` and fires
  only when HEAD SHA changes).
- **Execution & permissions:** Optional confined shell command step plus fully
  configurable agent step (`none`, `read_only`, `worktree`, or `custom` tool
  allowlist that automatically uses an isolated worktree if write tools are
  selected), with optional per-routine provider and model overrides.
- **Delivery & UI/CLI:** Delivers run outputs to Lead Chat (with a `ROUTINE`
  badge), Memory, both, or run log only. Managed via the top-level **Routines**
  screen (`/routines`, with starter templates, `Run now`, and expandable run
  history) and `agent-knots routine` CLI commands.

## Completed in the Review workbench & Explain pass

- **Two-part Review layout (`/review`):** Top overview with 4 KPI counters
  (`Waiting on review`, `Ready to approve`, `Needs attention`, `Total diff
  volume`) and a collapsible, filterable jump queue (`All`, `Ready`,
  `Needs attention`, `Urgent`), paired with an interactive workbench below.
  Approving, sending back, or discarding immediately removes the task from
  both queue and workbench, advances to the next waiting review, and shows
  a dismissible confirmation banner with one-click **Merge into `main`** /
  **Open pull request** when commits are ready.
- **GitHub-style DiffView:** Supports **Unified** and **Split** (side-by-side)
  modes with aligned line numbers, inline clickable `⇕ Expand N unchanged lines`
  context bars backed by `GET /api/review/diff?full=true` (`-U999999`),
  one-click **Full file** and **Wrap** toggles, and lightweight Atelier-themed
  language syntax highlighting (shared with Agent Thread's Diff tab).
- **Helper-model `✦ Explain` walkthrough rail:** Switches the right rail
  between `Brief` and `✦ Explain` (`POST /api/review/explain` with
  diff-hash caching + `POST /api/review/explain/ask` for follow-up Q&A).
  Generates a structured justification overview, clickable numbered steps that
  switch files and highlight exact diff line ranges, `Worth double-checking`
  risk callouts with one-click `→ Turn into change request`, and animated
  working ellipsis indicators while the Helper model runs.

## Completed in the Workflow stage gates & auto-dispatch pass

- **Per-stage entry gates:** Configurable per stage in `/workflows`
  (`require_criteria_met`, `require_deps_done`, `require_branch_up_to_date`,
  `require_clean_worktree`, and confined `test_command` with timeout).
  Enforced strictly for agents on `update_task_status`; humans see a
  structured gate-failure dialog (`HTTP 409`) on Kanban Board and Task Detail
  with an explicit **Force move anyway** override logged to task progress.
  Includes a dry-run preview endpoint (`GET /api/tasks/{id}/gates?status=...`).
- **On-enter actions:** Beyond auto-starting workflow agent roles, stages can
  now **Notify Lead chat** (`source="workflow"`), **Run a shell command**
  (logged to task progress), or **Trigger a scheduled Routine** automatically
  whenever a task enters the stage.
- **Opt-in auto-dispatch queue ("Good to go" + workspace capacity):** Tasks
  can be flagged **⚡ Good to go** (`auto_dispatch`) via the Board/Task
  Detail/create-edit UI or Lead/agent task tools (`create_task`/`update_task`).
  Workspaces opt in via **Auto-pick ready tasks** (`auto_assign`) and a
  **Max concurrent agents** cap (`max_concurrent`), editable in Workspace
  settings and inline on `/workflows/:id`. A background dispatcher sweeps
  periodically and reacts immediately when tasks finish into Review/Done,
  picking up ready `Open` tasks in priority + FIFO order, honoring
  dependencies and `in_progress` stage gates, and firing the workflow's
  enabled `IS_STARTED` role (e.g. Builder) or a standard autonomous writer.

## Completed in the Container runtime pass

- **Execution-sandbox container per session (`src/agent_knots/container/`):**
  Keeps Strands, LLM API keys, Vault plaintext, and `state.db` on the host
  while running `shell`, background commands, custom tools, and Agent Thread's
  PTY Terminal tab inside a hardened Docker or Podman container
  (`--cap-drop=ALL`, `--security-opt=no-new-privileges`, host UID/GID, CPU,
  memory, and PIDs caps). Automatically mounts linked git worktree metadata
  so `git status`/`diff`/`commit` work natively at `/workspace`.
- **Maintainable images & multi-stack support:** Ships a content-hashed
  polyglot `Dockerfile.sandbox` (`agent-knots-sandbox:<sha12>`), language
  presets (`node:22-bookworm`, `python:3.12-slim`, `golang:1.23-bookworm`,
  `rust:1-bookworm`, `ubuntu:24.04`), arbitrary custom image tags, and
  auto-detected content-hashed repo Dockerfiles (`.agent-knots/Dockerfile`),
  plus per-task `container_image` / `container_network` overrides and
  Settings → **Containers** management (status, rebuild, prune).
- **Isolated localhost preview passthrough:** Supports `isolated` (Docker
  `--internal` bridge — zero outbound internet, host-reachable IP), `bridge`
  (online), and `none` (air-gapped). Dynamic loopback TCP forwarders
  (`POST /api/agent/{id}/preview-port`) map any container port to a free
  `127.0.0.1:<port>` with automatic URL rewriting in Agent Thread's Browser
  tab so SPAs, Vite HMR WebSockets, and parallel agents work with zero port
  collisions.
- **Lifecycle, zero-loss resilience & install:** Host bind-mounts preserve all
  files on disk for both git worktrees and plain non-git local folders across
  container stops. Containers suspend automatically when a task pauses in
  Review (and transparently recreate on reject/follow-up), stop cleanly on
  server shutdown, sweep orphans automatically on startup (plus a **Clean up
  orphans** button in Settings → Containers), auto-prune superseded hash tags
  on rebuild, and can be pre-built during installation via
  `./install.sh --with-containers`.
- **Lead container configuration:** Lead has `inspect_container_setup` and
  `configure_workspace_container` tools plus a **✦ Configure with Lead**
  shortcut in Workspace Settings.

## Current verification notes

- A complete `mistral-5-0-nano` run covered lead chat, planning, and task
  creation. It also covered building, review, approval, and local merge.
- The documented `https://api.mistral.ai/openai/v1` endpoint completed streamed
  agent, failover, and structured-output checks. Prompt-cache keys were accepted;
  hits remain best-effort.
- One Pillow advisory remains open with no fixed release. See
  [package-audit.md](package-audit.md).
