# Next steps

Recommendations from the cockpit evaluation, PR #31, and the Strands SDK
review.

## Recommended order

1. **Real-provider end-to-end verification.** Exercise lead chat, planning,
   task creation, a builder agent, review, approval, and merge with a real
   test model. Automated tests do not close this verification gap.
2. **Strands follow-ups in small passes.** Start with Helper model cleanup
   and cancellation, then spike context offloading and archiving. Evaluate
   local model failover, run limits, retries, and caching after those
   foundations. See [strands-features.md](strands-features.md) for current
   behavior, API details, and security constraints.
3. **Chat first, attach later.** Keep scratch conversations lightweight.
   Allow metadata attachment later, and use a new workspace session when
   repo work is needed because working directories and worktrees are bound
   at session start.
4. **Roadmap features.** Scheduler routines and container isolation are the
   next substantial features after the verification work.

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

- PR #31 is merged. PR #32 remains a draft for the docs, clean-install, and
  dependency updates.
- The last full run had 1088 passing Python tests and 1 skip. Ruff, the
  frontend build, lint, and targeted Playwright tests passed.
- A complete real-provider workflow remains unverified.
- One Pillow advisory remains open with no fixed release. See
  [package-audit.md](package-audit.md).
