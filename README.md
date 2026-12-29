<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="frontend/public/logoDark.svg">
    <img src="frontend/public/logo.svg" alt="agent-knots" width="320">
  </picture>
</p>

# agent-knots

> A self-hosted agent orchestrator you talk to. You stay in control.

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.14+](https://img.shields.io/badge/python-3.14+-blue.svg)](pyproject.toml)
[![CI](https://github.com/JamieDF/agent-knots/actions/workflows/ci.yml/badge.svg)](https://github.com/JamieDF/agent-knots/actions/workflows/ci.yml)

agent-knots is a self-hosted orchestrator for AI agents, built around a
conversation. You talk to a **lead agent** for your workspace. It
answers questions, plans, turns work into tasks, and hands real changes
to agents that each work on their own branch in their own git worktree.
When they finish, it tells you what they did. You can watch any agent
work in real time from a browser or terminal, and take over mid-task
whenever you want.

Work is tracked against tasks, not a single chat session, and
everything survives a restart. Leads pick up where they left off, and
every agent's transcript is kept.

Built on [Strands Agents SDK](https://github.com/strands-agents/sdk-python).
Provider-agnostic: point it at OpenAI, Anthropic, Ollama, DeepSeek, or
any OpenAI-compatible API, including a model you run yourself.

---

## Quickstart

```bash
git clone https://github.com/JamieDF/agent-knots.git
cd agent-knots
./install.sh

# Launch the web cockpit (GUI is the default and primary surface).
agent-knots launch --port 8080
# → http://127.0.0.1:8080/?token=...
# First launch opens a setup wizard in the browser to configure your
# model provider (API key, model, base URL). No manual config needed.

# Or launch the TUI instead
agent-knots launch --tui
# → j/k navigate, Enter focus, a assume, r relinquish, t tools, d delete, q quit
```

`install.sh` installs [`uv`](https://docs.astral.sh/uv/) if missing, syncs
Python dependencies, builds the web frontend (needs Node.js; skipped with
a warning if not found), and installs the `agent-knots` command globally
via `uv tool install`. Safe to re-run.

**Skipping the setup wizard** (scripted installs, CI, containers): export
`AGENT_KNOTS_API_KEY` / `AGENT_KNOTS_MODEL` / `AGENT_KNOTS_BASE_URL` before
first launch. That makes `configured` true before the wizard would even
ask. See [`docs/quickstart.md`](docs/quickstart.md).

---

## Features

- **Lead chat**: the home screen is a conversation with the lead for the
  current workspace, or with a global lead across all of them. The lead
  can read the repo and its history, but it never edits. Real changes go
  to agents it starts. Their reports and questions show up in the
  conversation as cards, and a side rail lists the lead's agents and
  anything waiting on you. Messages sent while the lead is busy are
  queued, not run on top of what it's doing. Before changing anything it
  proposes a plan as a card: tick the tasks you want, then start agents,
  only create the tasks, or ask for changes.
- **Subagents**: any top-level agent can start up to four others
  (`spawn_agent`), check on them, message them, or stop them. Each child
  works in the same workspace on its own branch, and its result or
  question is posted back into the parent's conversation, so nothing
  has to poll.
- **A worktree per agent**: every agent that writes gets its own git
  worktree under `~/.agent-knots/worktrees/`, on a readable branch
  (`knots/<task-title>`). Your own checkout never moves, and agents on
  different tasks never share files. Review, approve and merge all find
  the right worktree.
- **Survives restarts**: sessions, their transcripts and their model
  conversations are stored in SQLite. After a crash or restart,
  interrupted agents are listed in history with their full transcript,
  and leads resume with the same conversation.
- **Sessions**: start and stop agents from the web UI, TUI, or CLI, each
  running in-process (container isolation is on the roadmap) and given a
  human-readable name (e.g. "sleepy-panda") instead of a raw id. A
  session pauses once its task reaches review (so rejecting a change
  with feedback resumes the same conversation) and stops for real once
  the task reaches done or abandoned. A session can also run on its own
  with no repo attached, as a scratch chat.
- **Advisory agents**: an advisory role (e.g. a read-only reviewer) can
  share a task alongside the main agent.
- **Workflows**: named sets of board stages and agent roles (Planner,
  Builder, Reviewer: when each starts, which model, its prompt). Each
  workspace uses one; switching never changes a task's status.
- **Appearance**: four themes (shape and type) and four palettes
  (colour) in any combination, a font choice, light / dark / match
  system, text size and width. Saved in your settings, so it follows
  you between devices.
- **Live observability and control**: watch an agent's terminal, files, and
  command log in real time, not just its chat output, and take over any
  agent mid-task from a browser or terminal.
- **Tasks**: SQLite-backed (`state.db`), Draft → Open → In Progress → Review → Done, with
  a review gate only a human can pass, dependencies, acceptance criteria,
  and a configurable Kanban board. A workspace-attached agent always knows
  which workspace it's in and can only create, read, or list tasks inside
  it. Starting a session for a task uses that task's workspace.
- **Playground**: one click on a fresh install stands up a real
  half-built project — a colour palette generator that was itself built
  with agent-knots — arriving with the genuine tasks that built it.
  Seven done, one waiting on review, three never started, each with the
  real progress log from the agent that worked it. Somewhere to look
  around before setting up a workspace of your own.
- **Managed workspaces**: point a workspace at a repo URL or a folder you
  already have, and agent-knots clones it into a folder it owns
  (`~/agent-knots/workspaces/<repo>/` by default, configurable). Agents
  work on the copy, so the checkout open in your editor is never touched
  and they always start from a clean tree. A workspace doesn't have to
  be a repo at all — leave it blank and you still get a real folder,
  shared by every session in that workspace. Pointing straight at an
  existing folder is still supported, and is what every pre-existing
  workspace does.
- **Review**: a two-part review workbench for tasks sitting in review —
  a top overview with KPI counters and a filterable, collapsible queue to
  jump straight to any task, paired with a GitHub-style diff viewer
  supporting **Unified** and **Split** (side-by-side) modes, inline
  unchanged-context expansion, full-file viewing, line wrapping, and
  language syntax highlighting. Includes a Helper-model **✦ Explain**
  guided walkthrough rail with clickable diff-line highlights, risk
  checks, follow-up Q&A, and one-click change-request pre-fill. Approve
  (per file or all at once) to commit, clear the task cleanly from the
  queue, and advance to the next review — or reject with notes straight
  back to the agent. Works on non-git workspaces too.
- **Routines**: user-configurable scheduled routines on 5-field cron,
  one-shot, or `git_poll` triggers, combining an optional confined shell
  command with configurable agent permissions (`none`, `read_only`,
  `worktree`, or a custom tool allowlist) and delivery to Lead Chat,
  Memory, both, or run log only. Managed from `/routines` or
  `agent-knots routine`.
- **Finishing a task**: approved work doesn't stop on its branch. Once a
  task is done, **Merge into main** lands it on the workspace's base
  branch — or **Open pull request** does it through GitHub instead, via
  the `gh` CLI. Chosen per workspace, because it isn't a preference:
  merging locally suits a solo or local repo, a PR suits a team repo
  with a protected mainline. Either can be set to happen automatically
  as part of approving.
- **Vault**: AES-256-GCM encrypted credential store. Tasks can list required
  credentials in the create/edit form, API, or CLI for env-mode shell injection,
  keeping raw values out of the agent's context. Manifest imports can populate
  the same list. Importing a manifest into your own workspace only works through
  the API with `seed_tasks: true`. The UI has no option for it.
- **Optional experiments**: context offload/archive and one named failover
  provider are available in Settings → Runs, both off by default. Failover
  validates matching context windows before starting a task.
- **Providers**: OpenAI, Anthropic, Ollama, MiniMax, DeepSeek, or any
  OpenAI-compatible API (a local llama.cpp or vLLM server works),
  configurable per workspace. Models that stream their reasoning show it
  as a collapsible "thinking" line.
- **Policies**: "No sudo" refuses any shell command that uses `sudo`.
- Also included: a TUI cockpit, custom shell-command tools, multi-workspace
  project grouping, and per-app accessibility settings.

See [`roadmap.md`](roadmap.md) for what's not built yet.

---

## CLI Reference

```
agent-knots
├── session
│   ├── start [--task <id>] [--project <id>] [--mode agent|assistant] [--prompt <text>]
│   └── list
├── launch [--tui] [--port 8080] [--host 127.0.0.1]
├── settings
│   └── show
├── task
│   ├── create <title> [--priority low|medium|high|urgent] [--criteria ...]
│   ├── list [--status open] [--project <id>]
│   ├── show <id>
│   ├── update <id> [--status <s>] [--assign <agent>]
│   └── delete <id>
├── vault
│   ├── init, unlock, lock, status
│   ├── add <id> [--value ...] [--tag ...]
│   ├── list, show <id>, remove <id>
│   ├── audit [--credential <id>] [--limit <n>]
│   └── template
│       ├── add <cred-id> --name <n> [--env <json>] [--file <path>] [--wrapper <cmd>]
│       ├── list <cred-id>, show <cred-id> <name>
│       └── remove <cred-id> <name>
├── project
│   ├── create <id> --name <n> [--repo <url>] [--managed] [--init-git] [--branch <b>] [--tag ...]
│   ├── list, show <id>
│   ├── update <id> [--name ...] [--repo ...] [--branch ...]
│   └── delete <id>
├── playground            # maintainer tooling for the demo repo
│   ├── export --project <ws> [--repo <path>]
│   └── show <repo>
└── version
```

---

## Architecture

```
┌─ agent-knots ──────────────────────────────────────┐
│                                                   │
│   Web UI (React SPA)    TUI (Textual)             │
│       ↕ REST + SSE         ↕ asyncio.Queue        │
│   ┌────────────────────────────────────────────┐ │
│   │         FastAPI web server                  │ │
│   │  Token auth, SSE streaming, REST API        │ │
│   └────────────────┬───────────────────────────┘ │
│                    │                              │
│   ┌────────────────▼───────────────────────────┐ │
│   │     Session Manager                         │ │
│   │  Lead · subagents · worktree per writer      │ │
│   │  ┌──────────────────────────────────────┐  │ │
│   │  │  Strands Agent (any provider)          │  │ │
│   │  │  Tools: editor, shell, tasks, agents   │  │ │
│   │  │  Sandbox: cwd isolation + path guard  │  │ │
│   │  └──────────────────────────────────────┘  │ │
│   └────────────────────────────────────────────┘ │
└───────────────────────────────────────────────────┘
```

## Project layout

```
agent-knots/
├── frontend/                  # Vite + React SPA (web cockpit)
│   └── src/
│       ├── views/             # LeadChat (/), Dashboard (/agents), Tasks,
│       │                      # TaskDetail, AgentThread, Review, Workflows, Settings
│       ├── components/        # Topbar, TaskDialog, WorkspaceDialog, Markdown, ...
│       └── lib/               # API client, SSE client, workspace context
├── src/agent_knots/
│   ├── cli/                   # Typer CLI entry point + commands
│   ├── cockpit/
│   │   ├── tui/               # Textual TUI (overview, focus, tools)
│   │   └── web/               # FastAPI server (auth, SSE, REST, SPA shell)
│   ├── session/               # SessionManager, runtime, lead, subagents, persistence
│   ├── storage/               # SQLite state.db and store factories
│   ├── task/                  # Task models, SQLite store, Strands tools for agents
│   ├── vault/                 # AES-256-GCM crypto + file store
│   ├── project/               # Workspace models + SQLite store
│   ├── tools/                 # Tool registry, defaults, custom tools
│   ├── wastebin.py            # Ended-session history (transcripts in state.db)
│   ├── names.py                # Human-readable session names ("sleepy-panda")
│   ├── gitutil.py             # Branch names, worktrees, diffs, merge
│   ├── settings.py            # Global settings (SQLite config blob)
│   ├── provider.py            # Model provider resolution (CLI/env/settings)
│   ├── isolation.py           # Workspace sandbox config
│   └── sandbox_tools.py       # Sandboxed shell/editor tools
├── tests/                     # Python unit tests
├── docs/                      # ADRs, architecture, plan
└── pyproject.toml
```

---

## Testing

```bash
# Python unit tests
uv run pytest -q

# Playwright e2e tests against a running server on :8090
cd frontend && npx playwright test

# End-to-end run of a real agent on the playground repo
uv run python scripts/e2e_playground_agent.py
```

The Playwright tests that start agents need a real model configured. With
a slow local model, raise the timeout (`--timeout=900000`) and the e2e
script's `E2E_*_TIMEOUT` variables. The setup-wizard tests only run on an
unconfigured install. Before opening a pull request, run ruff, pytest, and
the frontend build and lint locally.

---

## Status

**Alpha.** The conversation-first core (lead, subagents, worktrees,
persistence) is covered by automated tests and has been used with a local
OpenAI-compatible model, MiniMax M2.7, and DeepSeek. A complete run covered
lead chat, planning, task creation, building, review, approval, and local
merge with `mistral-5-0-nano`.
See [`docs/next-steps.md`](docs/next-steps.md) for the verification and
Strands follow-up plan, and [`roadmap.md`](roadmap.md) for substantial
features.

---

## Contributing

Contributions welcome. See [`CONTRIBUTING.md`](CONTRIBUTING.md) for dev
setup, coding conventions, and the PR process. [`roadmap.md`](roadmap.md)
tracks what's shipped and what's next. [`docs/next-steps.md`](docs/next-steps.md)
records recommendations from the recent cockpit evaluation.
[`CHANGELOG.md`](CHANGELOG.md) has the full history.

---

## License

MIT. See [`LICENSE`](LICENSE).
