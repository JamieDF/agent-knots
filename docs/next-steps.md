# Next steps

Recommendations from the cockpit evaluation, PR #31, and the Strands SDK
review.

## Recommended order

1. **Chat first, attach later, and roadmap features.** Keep scratch
   conversations lightweight and allow metadata attachment later. Use a new
   workspace session when repo work is needed because working directories and
   worktrees are bound at session start.
2. **Scheduler routines and container isolation.** These remain the next
   substantial features.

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
such as compaction. The Runs settings use this name now. Memory and knowledge
summaries still have separate selectors. A helper model supports a session. A
subagent is a separate worker session.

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

## Current verification notes

- A complete `mistral-5-0-nano` run covered lead chat, planning, and task
  creation. It also covered building, review, approval, and local merge.
- The documented `https://api.mistral.ai/openai/v1` endpoint completed streamed
  agent, failover, and structured-output checks. Prompt-cache keys were accepted;
  hits remain best-effort.
- One Pillow advisory remains open with no fixed release. See
  [package-audit.md](package-audit.md).
