"""The No sudo policy is enforced in the agent's shell tool."""

from __future__ import annotations

import pytest

from agent_knots.policies.models import ENFORCED_KEYS
from agent_knots.policies.store import PolicyStore
from agent_knots.sandbox_tools import make_sandboxed_shell


def _shell(tmp_path):
    tool = make_sandboxed_shell(str(tmp_path))
    return getattr(tool, "_tool_func", tool)


def _set_no_sudo(enabled: bool) -> None:
    store = PolicyStore()
    policies = store.list()
    for p in policies:
        if p.key == "no_sudo":
            p.enabled = enabled
    store.save(policies)


def test_no_sudo_is_marked_enforced():
    assert "no_sudo" in ENFORCED_KEYS


def test_enforced_comes_from_code_not_from_a_stale_saved_copy():
    store = PolicyStore()
    policies = store.list()
    for p in policies:
        p.enforced = False  # what an older install would have saved
    store.save(policies)
    assert {p.key for p in PolicyStore().list() if p.enforced} == set(ENFORCED_KEYS)


@pytest.mark.parametrize(
    "command", ["sudo id", "ls && sudo rm x", "cat f | sudo tee g", "(sudo id)"],
)
def test_sudo_commands_are_refused_when_enabled(tmp_path, command):
    _set_no_sudo(True)
    out = _shell(tmp_path)(command=command)
    assert out["exit_code"] == 1
    assert "No sudo policy" in out["error"]


def test_ordinary_commands_still_run(tmp_path):
    _set_no_sudo(True)
    out = _shell(tmp_path)(command="echo pseudo-visudo")
    assert out["exit_code"] == 0
    assert "pseudo-visudo" in out["stdout"]


def test_nothing_is_refused_when_disabled(tmp_path):
    _set_no_sudo(False)
    out = _shell(tmp_path)(command="sudo -n true")
    assert "No sudo policy" not in (out.get("error") or "")
