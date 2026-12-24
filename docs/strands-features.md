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

## Recommended order

Follow the three-step order in [next-steps.md](next-steps.md#recommended-order).
The SDK evaluations below expand steps 1 and 2.

- **Context management:** Spike context offloading and archiving alongside
  `LateCompaction`. Preserve transcripts, task context, and lead dormancy
  before replacing current behavior. Dynamic tool loading and `model_info`
  can reduce context pressure.
- **Local model failover:** Evaluate `ModelRouter` for fallback between local
  models and providers. Use candidates with similar context windows and
  account for its streaming and structured-output limitations.
- **Run limits and usage:** Evaluate turn and token limits across lead and
  nested subagent calls to stop runaway work. Usage reporting can help with
  diagnostics and budgeting. Cost tracking remains optional for local models.
- **Retries and caching:** Evaluate configurable backoff with jitter and
  prompt caching where the provider supports them.

## Later evaluations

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

The APIs in this document were inspected in the installed SDK. Helper model
cleanup and cancellation are implemented. The remaining recommendations have
not been implemented by this documentation pass.
A complete `mistral-5-0-nano` run covered lead chat, planning, task creation,
building, review, approval, and local merge.
