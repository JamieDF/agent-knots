"""Policy rule model + defaults."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Policy:
    key: str
    label: str
    description: str = ""
    enabled: bool = False
    value: str = ""  # e.g. the dollar amount for spend_cap; unused by pure toggles
    enforced: bool = False  # whether this key actually has a real enforcement hook


DEFAULT_POLICIES: list[Policy] = [
    Policy(
        key="migrations_guard",
        label="Guard database migrations",
        description="Warn before an agent runs a schema migration.",
        enabled=False,
        enforced=False,
    ),
    Policy(
        key="pause_after_test_failures",
        label="Pause after 2 test failures",
        description="Stop and ask for guidance after repeated test failures in one session.",
        enabled=False,
        enforced=False,
    ),
    Policy(
        key="spend_cap",
        label="Daily spend cap",
        description="Block new sessions once today's estimated spend reaches this amount (USD).",
        enabled=False,
        value="10.00",
        enforced=True,
    ),
    Policy(
        key="no_sudo",
        label="No sudo",
        description="Refuse to run commands that invoke sudo.",
        enabled=False,
        enforced=True,  # sandbox_tools.make_sandboxed_shell checks it per command
    ),
]


# Which policies have a real enforcement hook. Decided by the code, not by
# whatever a saved copy of the list says, so shipping an enforcement hook
# (or removing one) takes effect for existing installs too.
ENFORCED_KEYS: frozenset[str] = frozenset(p.key for p in DEFAULT_POLICIES if p.enforced)
