# Quickstart

The GUI is the primary way to use agent-knots, and the default:
`./install.sh` then `agent-knots launch` gets you a setup wizard in the
browser with no manual config. This walkthrough goes a bit deeper than
that: vault, tasks, and a full session lifecycle from the CLI, for
scripting and automation.

## Prerequisites

- `git`, and either an internet connection for `install.sh` to fetch
  [`uv`](https://docs.astral.sh/uv/) or `uv` already installed
- **Node.js** (to build the web cockpit frontend; skipped with a warning
  if missing — the CLI/TUI still work, but the web cockpit falls back to
  a minimal shell with no setup wizard)
- An **LLM API key** for any OpenAI-compatible provider (MiniMax,
  DeepSeek, OpenAI, Ollama, etc.), or the URL of a model server you run
  yourself (llama.cpp, vLLM, LM Studio, ...)

## Install

```bash
git clone https://github.com/JamieDF/agent-knots.git
cd agent-knots
./install.sh
```

This installs `uv` if it's missing, runs `uv sync`, builds the web
frontend, and installs the `agent-knots` command globally via
`uv tool install`. Safe to re-run. Verify:

```bash
agent-knots version
# agent-knots 0.2.0
```

If you're working from source without running `install.sh` (e.g.
contributing), prefix commands with `uv run` instead — `uv run agent-knots
version`, etc.

## Configure a model provider

**Via the GUI:** `agent-knots launch` opens a setup wizard
automatically on first launch — pick a provider preset (OpenAI, MiniMax,
DeepSeek, Anthropic, Ollama, or custom), paste an API key, done. No
manual file editing.

**Via env vars, e.g. for scripted installs or CI** — settings resolve in
this order: CLI flags → `AGENT_KNOTS_*` env vars → settings stored in
`~/.agent-knots/state.db`. Exporting the env vars also skips the GUI
wizard (it checks the same resolution order):

```bash
export AGENT_KNOTS_MODEL=minimax-m2.7
export AGENT_KNOTS_BASE_URL=https://api.minimax.io/v1
export AGENT_KNOTS_API_KEY=<your-minimax-key>
```

A self-hosted OpenAI-compatible server works the same way. Use the model
id its `/v1/models` endpoint lists:

```bash
export AGENT_KNOTS_BASE_URL=http://my-model-box:8080/v1
export AGENT_KNOTS_MODEL=<model id from /v1/models>
export AGENT_KNOTS_API_KEY=<its key, or any placeholder if it has none>
```

Persistent settings (provider profiles, finish behaviour, etc.) are
edited in the Settings screen after first launch; they live as a JSON
blob inside `state.db`, not a hand-edited YAML file.

All persistent state lives under `~/.agent-knots/` (override with
`AGENT_KNOTS_HOME=/some/path`). `state.db` (tasks, workspaces, settings,
and every session's transcript and conversation) and subdirectories such
as `vault/` and `worktrees/` (one git worktree per agent that writes) are
created on first use.

## Conversation compaction

Settings → Runs controls how long conversations use their context. When a
conversation approaches the model's context limit, `LateCompaction` replaces
older messages with a summary while preserving the first message and the
configured number of recent messages.

If a conversation overflows and there is nothing old enough to summarise,
the longest messages are cut down to their start and end so the model can
still answer. The chat shows a notice when this happens.

**Helper model** selects an optional provider for that summary. Leave it on
**The session's own model** to use the main model. The setting applies when
each lead or subagent session is built. Existing `compaction_provider`
settings are unchanged. A smaller local model can write summaries if its
context holds the input and it follows the summary instructions reliably.

Memory curation and knowledge document summaries have separate provider
selectors in Settings → Memory and Settings → Knowledge. Those selectors
remain separate. See [architecture.md](architecture.md#models-and-context)
for the current model roles.

## Stopping and disconnecting

Stop cancels the current turn and leaves the session usable. Foreground
commands and pending questions are cancelled too. SDK background tasks and
tracked background shell processes survive Stop. Delete ends the session and
cleans those up.

Closing an event stream only removes that subscriber. It does not stop the
session or other subscribers.

## Initialize the vault

```bash
agent-knots vault init
# Choose a passphrase: ********
# Confirm passphrase: ********
# Vault initialized and unlocked.
```

Lock it with `agent-knots vault lock`, unlock with `agent-knots vault
unlock`. Everything below also works from the web cockpit — Settings has
a Vault section with the same unlock/credentials/audit-log flow.

## Add a credential

```bash
agent-knots vault add github-work --description "GitHub PAT for work" --tag github --tag work
# Credential value: ********
# Confirm value: ********
# Credential 'github-work' added.

agent-knots vault list
agent-knots vault audit
```

Credentials are encrypted at rest (AES-256-GCM, argon2id-derived keys).
Attach an injection template so a tool knows how to consume it:

```bash
agent-knots vault template add github-work \
  --name gh_cli_env --env '{"GH_TOKEN": "$value"}'

agent-knots vault template list github-work
agent-knots vault template show github-work gh_cli_env
```

> Task create and edit forms omit `required_credentials`. Workspace and
> playground manifest imports can populate the field, and sessions then apply
> env-mode templates for those credentials. A general `vault_use` command
> runner is still to come. See
> [`examples/templates/`](../examples/templates/) for starter templates.

## Create a project

```bash
agent-knots project create my-app \
  --name "My App" --repo "[email protected]:me/my-app.git"
# Project created: my-app

agent-knots project list
agent-knots project show my-app
```

## Create a task

```bash
agent-knots task create "Add dark mode toggle to settings" \
  --project my-app \
  --priority medium \
  --criteria "Toggle visible in /settings/appearance" \
  --criteria "Choice persists across sessions"
# Task created: T-...
```

```bash
agent-knots task list
agent-knots task show T-...
```

## Start a session

```bash
agent-knots session start --task T-... --mode agent \
  --prompt "Add the dark mode toggle described in the task."
```

The session runs in the foreground and streams events to your terminal.
(`--detach` is not implemented yet — use the cockpit, below, to run
multiple sessions and monitor them without blocking your shell.)

```bash
agent-knots session list
```

## Scratch sessions and plain folders

A session does not need a task, workspace, or git repo:

```bash
agent-knots session start --prompt "Help me think through an idea"
```

These scratch sessions get their own working directory and show "No repo
attached" in the UI. A workspace can also be a plain folder without git.
Review and task tracking work there too.

## Watch progress

```bash
agent-knots task show T-...
```

The task's progress log fills in as the agent logs each meaningful action
(this happens automatically via hooks — no manual `log_progress` calls
needed from a well-behaved agent).

## Launch the cockpit

```bash
# Web (primary surface, default)
agent-knots launch --port 8080
# → http://127.0.0.1:8080/?token=...

# TUI
agent-knots launch --tui
# → j/k navigate, Enter focus, a assume, r relinquish, t tools, d delete, q quit
```

The web cockpit opens on the **lead chat**: a conversation with the lead
agent for the selected workspace, or with the global lead when "All
workspaces" is selected. Ask it anything about the repo, or ask for a
change. It plans the work, starts an agent on its own branch
(`knots/<task-title>`, in a worktree under `~/.agent-knots/worktrees/`),
and reports back in the chat when the agent is done. Your own checkout
is never touched. The agents themselves are listed on the **Agents**
screen (`/agents`), where you can open any one to watch or take over.

If agent-knots restarts, the lead picks the conversation back up, and
agents that were running show up in history as interrupted, with their
transcripts.

The web cockpit is the primary surface and gets active development. The
TUI shows live agent status and lets you start sessions, but lags behind
the web UI in features (no task screen, no multi-turn sending, no vault
UI).

## What's next?

- **Read [docs/architecture.md](architecture.md)** to understand the
  design.
- **Check [roadmap.md](../roadmap.md)** at the repo root for what's done
  and what's next.
- **Open an issue** if you find a bug or want a feature.
