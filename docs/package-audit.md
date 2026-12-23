# Package audit

## Current result

- Frontend: `npm audit` reports 0 vulnerabilities after `npm update` within the existing semver ranges. The initial audit found 6, including 1 critical.
- Python: `uv audit` reports 1 open advisory after targeted security updates. The initial audit found 143.
- Full verification after the updates: 1088 Python tests passed and 1 skipped. Ruff, the frontend build, and lint passed.
- A clean worktree install completed successfully. The installed command reported `agent-knots 0.2.0`, used the locked Strands and Pillow versions, and served the web UI with HTTP 200.

Run the audits with:

```bash
uv audit
cd frontend && npm audit
```

## Open advisory

`GHSA-rr9w-vmjp-9cg9` affects Pillow 13.0.0. ImageMath division or modulo can raise a hardware exception for `INT32_MIN` divided by `-1` on a crafted mode-`I` TIFF. There is no fixed Pillow release at the time of this audit, so `uv audit` exits nonzero. This is recorded rather than silently ignored. Re-run the audit when Pillow publishes a fix.

## Compatibility notes

`strands-agents-tools` stays below 0.9 because 0.9 removes the calculator. The replacement suggested upstream is a shell tool, which has a different security boundary from the calculator's AST allowlist.

The 0.8 tools releases cap Pillow below 13. `tool.uv.override-dependencies` therefore allows Pillow 13 while retaining the calculator. This override needs review if the calculator is ever migrated or removed.

`LateCompaction._generate_summary_with_model` now accepts and forwards the invocation context added by Strands 1.70. The minimum Strands versions in `pyproject.toml` match the tested releases.

The wider SDK API review and proposed adoption order are recorded in
[strands-features.md](strands-features.md). Those features remain proposals
until their own implementation and verification passes land.

Other outdated direct dependencies are left for a separate compatibility pass. Review them with `uv tree --outdated --depth 1` and `cd frontend && npm outdated` rather than upgrading every major version at once.
