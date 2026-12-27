# Strands SDK features

This document records the review of `strands-agents` 1.70.0 and
`strands-agents-tools` 0.8.12. It separates current behavior from proposed
work.

## Current model roles

- **Main model:** each lead or subagent session uses its resolved provider
  for conversation and tool calls. A subagent is a full session with its own
  task, tools, conversation, and usually its own branch and worktree.
- **Helper model:** Settings → Runs labels this **Helper model**. The stored
  `compaction_provider` setting selects a saved provider for
  `LateCompaction`. An empty selection uses the session's main model.
  `SessionManager.start()` builds this manager for every session, so lead and
  subagent conversations can each use it.
- **Memory and knowledge models:** memory curation and task summaries use
  the curator provider from Settings → Memory when explicitly set, otherwise
  fall back to the Settings → Runs **Helper model** (`compaction_provider`),
  and then to the main default provider. Knowledge document summaries use the
  Settings → Knowledge selection and fall back through the curator and Helper
  model. These calls do not use Strands `aux_model`.
- **Strands `aux_model`:** `SessionManager.start()` does not currently pass
  it to `Agent`. It applies only to SDK side calls that support it. Our
  custom compaction, memory, and knowledge calls need explicit model wiring.

## Helper model terminology

**Helper model** is the user-facing term for an optional model that performs
support work for a session. The Runs settings use this name for compaction.
The stored `compaction_provider` key is unchanged for compatibility.

A helper model supports a session. A subagent performs work as a separate
session. `aux_model` remains the Strands API detail. Memory curation, task
summaries, and knowledge summaries now inherit the global Helper model when
no dedicated override is set.

## Cancellation behavior

- Stop cancels the current turn and leaves the session usable. It signals the
  SDK stream, foreground shell commands, custom commands, and review checks.
  Pending questions are released as cancelled.
- Cooperative cleanup gets one second before the asyncio task is forced to
  stop.
- SDK background tasks and tracked `background=true` shell processes survive
  Stop. Full session stop cancels the SDK tasks and kills the shell processes.
- Closing an event stream removes only that subscriber. It does not cancel the
  session or other subscribers.

## Context and reliability behavior

- **Current context management:** `LateCompaction` remains the default. It
  preserves the first message and recent messages.
- **Context spike:** Optional `context_offload` uses the SDK `ContextManager`
  with tool-result truncation, late summarisation, and a caller-scoped local
  archive. It is off by default. The archive keeps its namespace when a session
  resumes, so offloaded originals remain retrievable.
- **Router spike:** Optional `failover_provider` builds an ordered `ModelRouter`
  with one named fallback and one switch. It is off by default. Matching context
  windows are validated before task or branch changes. `agent.model` still names
  the primary, while usage and cost are attributed to the actual candidate.
  Direct structured-output calls bypass the router; normal invocations can fail
  over. A partial streamed answer can be followed by the replacement's full answer.
- **Run limits:** The Runs settings have `max_turns`, `max_total_tokens`, and
  `max_output_tokens`. Zero leaves a limit off. Spawned agents, later messages,
  and result delivery forward the SDK invocation context. The session API
  reports the stop reason and request usage, split by model.
- **Retries:** The Runs settings configure attempts, exponential delays, and
  jitter. Each agent gets a fresh strategy. Defaults are 6 attempts, 4 seconds
  initially, 240 seconds maximum, and no jitter. Connection failures and HTTP
  408, 409, 429, and 5xx are retryable. Client-side retries are disabled, so
  the attempt setting is the total request budget. Retry waits appear in chat.
  Connection failures stop after two quick retries. HTTP failures keep the
  configured backoff. Direct compaction summary calls get two short retries.
- **Prompt caching:** This is off by default. When enabled, the OpenAI-
  compatible path sends a stable `agent-knots-<session_id>` key. Retention can
  be the provider default, `in_memory`, or `24h`. Provider support varies.
  For Mistral, explicit retention is ignored and only the stable key is sent.
  Real Mistral requests have reported cached tokens through the session model
  and usage report. Hits are best-effort; fresh prefixes can still report zero
  cached tokens.

## Later evaluations

- Reconsider the opt-in context and router defaults only after more real-world
  use. Current defaults remain `LateCompaction` and the selected primary provider.
- Compare `SnapshotSessionManager` with current persistence and lead
  dormancy before adopting it.
- Consider Graph and Swarm only if they preserve worktree isolation,
  reporting, and task ownership.
- Add MCP reconnect and OAuth support when the MCP integration is built.

## Security and compatibility

- `programmatic_tool_caller` needs an optional extra and runs model-authored
  Python. It needs a security review before adoption.
- `python_repl` needs the same review. `web_fetch` and `http_request` need an
  SSRF review before they can replace the hardened knowledge crawler.
- `strands-agents-tools` stays below 0.9 because that release removes the
  calculator. See [package-audit.md](package-audit.md) for the calculator and
  Pillow constraints.
- Conversation managers and repository session managers are deprecated.
  New context work should target `context_manager` and storage.
- Several `strands_tools` imports are deprecated, including editor and
  shell. Their migration needs a separate compatibility pass.

## Verification status

The APIs in this document were inspected in the installed SDK. Adoption tests
cover default-off behavior, session-level failover, archive retrieval after
resume, structured-output routing, and early context-window validation. Real
Nano checks on `https://api.mistral.ai/openai/v1` completed a streamed agent
turn, streamed failover, direct structured output, and invocation-style
structured output. Prompt-cache keys were accepted and retention was omitted.
Real requests have reported cached tokens, but hits remain best-effort; a later
pair reported zero. A complete Nano run also covered lead chat, planning, task
creation, building, review, approval, and local merge.
