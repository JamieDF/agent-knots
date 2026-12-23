# Next steps

Recommendations from the cockpit evaluation, PR #31, and the Strands SDK
review.

## Recommended order

1. **Real-provider end-to-end verification.** Start with a small Mistral 5
   Nano tool-calling smoke test, then exercise lead chat, planning, task
   creation, a builder agent, review, approval, and merge. Automated tests do
   not close this verification gap.
2. **Helper model cleanup and cancellation.** Rename **Summary written by** to
   **Helper model**, preserve the stored `compaction_provider` setting, cover
   lead and subagent sessions, and improve Stop, disconnect, shell, and
   background-task cleanup. Evaluate Nano for compaction, memory curation,
   task summaries, and knowledge summaries after the smoke test.
3. **Context offloading and archiving.** Spike these alongside
   `LateCompaction`. Preserve transcripts, task context, and lead dormancy
   before replacing current behavior.
4. **Local model failover, run limits, retries, and caching.** Evaluate
   `ModelRouter`, request-wide limits and usage, backoff with jitter, and
   prompt caching where providers support them.
5. **Chat first, attach later, and roadmap features.** Keep scratch
   conversations lightweight and allow metadata attachment later. Use a new
   workspace session when repo work is needed because working directories and
   worktrees are bound at session start. Scheduler routines and container
   isolation remain the next substantial features after verification.

See [strands-features.md](strands-features.md) for current behavior, API
details, and security constraints.

## Mistral Nano candidate

[Mistral 5 Nano](https://docs.mistral.ai/models/mistral-5-nano) is a candidate
for step 1 and the Helper model evaluation in step 2. It is in Public Preview
and supports function calling, structured outputs, and a 1M-token context
window. Its API model IDs are `mistral-5-nano` and `mistral-5-0-nano`. Use
`mistral-5-0-nano` to pin the major and minor version during testing.

For the current OpenAI-compatible provider path, use these settings:

- **Base URL:** `https://api.mistral.ai/openai/v1`
- **Model ID:** `mistral-5-0-nano`
- **Context size:** `1000000` tokens in Settings → Models. Set this explicitly
  so compaction uses Nano's full window rather than the default when the
  provider response has no recognised context field.
- **API key:** a Mistral API key with access to this model

The [OpenAI-compatible endpoint](https://docs.mistral.ai/inference/conversations/chat-completion)
is also in Public Preview. Verify streaming, tool calls, structured outputs,
and error responses with a small live request before starting the full
workflow. Preview models and endpoints can change silently.

## Terminology

**Helper model** is the agreed term for an optional model that handles
support work such as compaction. The current UI still says **Summary written
by** until the follow-up implementation lands. A helper model supports a
session. A subagent is a separate worker session.

## Completed in the docs and install pass

- Docs and examples were checked against the current CLI and architecture.
- A clean worktree install completed successfully. The global command uses
  versions constrained from `uv.lock`, prints `agent-knots launch`, and
  serves the web UI successfully.
- Package audits and compatible updates are recorded in
  [package-audit.md](package-audit.md).
- The Strands API review and proposed adoption order are recorded in
  [strands-features.md](strands-features.md).

## Current verification notes

- A complete real-provider workflow remains unverified.
- One Pillow advisory remains open with no fixed release. See
  [package-audit.md](package-audit.md).
