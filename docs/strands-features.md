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
  the curator provider from Settings → Memory through direct HTTP calls.
  Knowledge document summaries use the Settings → Knowledge selection and
  fall back to the curator provider. These calls do not use Strands
  `aux_model`.
- **Strands `aux_model`:** `SessionManager.start()` does not currently pass
  it to `Agent`. It applies only to SDK side calls that support it. Our
  custom compaction, memory, and knowledge calls need explicit model wiring.

## Helper model terminology

**Helper model** is the user-facing term for an optional model that performs
support work for a session. The Runs settings use this name for compaction.
The stored `compaction_provider` key is unchanged for compatibility.

A helper model supports a session. A subagent performs work as a separate
session. `aux_model` remains the Strands API detail.

Later passes could explicitly use the same helper model for memory curation,
task summaries, and knowledge summaries. A global default with role or
session overrides is one design option under consideration.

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
- **Context spike:** `session/context_spike.py` builds the SDK `ContextManager`
  with tool-result truncation, late summarisation, and a local file archive.
  Comparison tests cover original retrieval and brief preservation. Sessions
  do not use this manager yet.
- **Router spike:** `session/routing_spike.py` builds an ordered `ModelRouter`
  and checks for matching known context windows. Sessions do not use it yet.
  `agent.model` still names the first candidate. Structured output bypasses
  the router. A partial streamed answer can be followed by the replacement's
  full answer.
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
  Direct Mistral API configurations require the provider default; explicit
  retention is rejected before sending. Real Mistral requests have reported
  cached tokens through the session model and usage report. Hits are
  best-effort; fresh prefixes can still report zero cached tokens.

## Later evaluations

- Compare the context spike with `LateCompaction` in real lead and dormant
  sessions. Preserve transcripts, task context, and lead dormancy before
  replacing current behavior.
- Enable router failover only after real streaming and structured-output
  checks. Keep candidate context windows comparable.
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

The APIs in this document were inspected in the installed SDK. Comparison
tests cover context archiving, router failover, limit stops, nested usage,
and transient retries. Context replacement and router adoption remain future
work. A complete `mistral-5-0-nano` run covered lead chat, planning, task
creation, building, review, approval, and local merge. Two small Nano requests
accepted the prompt cache key and finished within the turn limit. Neither
reported cached tokens, so an actual cache hit remains unverified.
