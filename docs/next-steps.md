# Next steps

Recommendations from the cockpit evaluation and the work in PR #31.

## Recommended order

1. **Docs and clean-install verification.** Check the quickstart from a clean checkout, update the architecture and command references, and verify the install script end to end.
2. **Package audit and compatible updates.** Review Python and frontend dependencies for updates and vulnerability findings, then run the full check suite after any changes. See [package-audit.md](package-audit.md) for the current result and the one open upstream advisory.
3. **Real-provider end-to-end verification.** Exercise lead chat, planning, task creation, a builder agent, review, approval, and merge with a real test model. Live model behavior remains untested.
4. **Chat first, attach later.** Keep scratch conversations lightweight. Allow metadata attachment later, and use a new workspace session when repo work is needed because working directories and worktrees are bound at session start.
5. **Roadmap features.** Scheduler routines and container isolation are the next substantial features after the verification work.

## Current verification notes

- PR #31 is merged. It covers workspace attachment, cockpit UI fixes, and the related documentation.
- The last full run had 1088 passing Python tests and 1 skip. Ruff, the frontend build, lint, and targeted Playwright tests passed.
- GitHub reported no CI checks for PR #31, so the verification was run locally.
- Commits in PR #31 are unsigned with the user's explicit approval after the sandbox signing service returned HTTP 403.
