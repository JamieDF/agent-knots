"""Tool registry — manages available tools (built-in + custom).

Custom tools are user-defined shell commands persisted to YAML.
They get wrapped as Strands tools at session creation time.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_knots.config import home_dir
from agent_knots.tools.defaults import DEFAULT_TOOLS, auto_approve_tools
from agent_knots.yamlfile import atomic_write_yaml, safe_read_yaml

# ── tool info ────────────────────────────────────────────────────────────────


@dataclass
class ToolInfo:
    """Metadata about a tool, for display in the UI."""
    name: str
    description: str = ""
    builtin: bool = True      # built-in vs custom
    enabled: bool = True       # user can disable tools
    created_at: float = 0.0


# ── custom tool ──────────────────────────────────────────────────────────────


@dataclass
class CustomTool:
    """A user-defined tool that wraps a shell command.

    Example:
        CustomTool(
            name="run_tests",
            description="Run the project test suite",
            command="pytest {path} -v",
            parameters=[{"name": "path", "type": "string", "description": "Test directory"}],
        )
    """
    name: str
    description: str = ""
    command: str = ""             # shell command with {param} placeholders
    parameters: list[dict[str, str]] = field(default_factory=list)
    enabled: bool = True
    created_at: float = field(default_factory=time.time)

    def to_strands_tool(
        self, cwd: str | None = None,
        cancel_signal_provider: Callable[[], threading.Event] | None = None,
        container: Any = None,
    ):
        """Convert to a Strands DecoratedFunctionTool.

        Args:
            cwd: Workspace directory to run the command in. Without this,
                the command runs in the server process's own working
                directory, which ignores any session workspace entirely.
            cancel_signal_provider: Returns the current turn's cancellation
                event, if the caller is a session.
        """
        from strands.tools import tool as _tool_dec

        from agent_knots.sandbox_tools import run_confined

        cmd = self.command
        params = self.parameters
        desc = self.description

        # Build a function that executes the command.
        def _custom_tool(**kwargs: Any) -> dict:
            # Substitute parameters into the command.
            resolved = cmd
            for p in params:
                key = p["name"]
                val = kwargs.get(key, "")
                resolved = resolved.replace("{" + key + "}", str(val))

            cancel_signal = cancel_signal_provider() if cancel_signal_provider else None
            if container is not None:
                return container.exec_command(resolved, cancel_signal=cancel_signal)
            return run_confined(resolved, cwd=cwd, cancel_signal=cancel_signal)

        _custom_tool.__name__ = self.name
        _custom_tool.__doc__ = desc
        return _tool_dec(_custom_tool, description=desc)

    def to_info(self) -> ToolInfo:
        return ToolInfo(
            name=self.name,
            description=self.description,
            builtin=False,
            enabled=self.enabled,
            created_at=self.created_at,
        )


# ── registry ─────────────────────────────────────────────────────────────────


class ToolRegistry:
    """Manages available tools: built-in + custom (YAML-persisted)."""

    def __init__(self) -> None:
        self._custom: dict[str, CustomTool] = {}
        self._load_custom()
        # Read once here (same pattern as _custom above) rather than
        # re-reading disabled_tools.yaml from disk on every list_builtin()/
        # toggle_builtin() call — a single toggle() on a built-in tool
        # used to hit disk twice (once via list_builtin()'s membership
        # check, once via toggle_builtin() itself). A fresh ToolRegistry
        # is instantiated per request (see cockpit/web/routes/tools.py),
        # so there's no cross-request staleness risk from caching this
        # for the instance's lifetime.
        self._disabled_builtins: set[str] = self._read_disabled_builtins()

    # ── built-in tools ───────────────────────────────────────────────────

    def list_builtin(self) -> list[ToolInfo]:
        """Return metadata for all built-in tools, reflecting disabled state."""
        return [
            ToolInfo(
                name=t.__name__,
                description=(t.__doc__ or "").split("\n")[0][:120] if t.__doc__ else "",
                builtin=True,
                enabled=t.__name__ not in self._disabled_builtins,
            )
            for t in DEFAULT_TOOLS
        ]

    # ── all tools ────────────────────────────────────────────────────────

    def list_all(self) -> list[ToolInfo]:
        """Return all tools (built-in + custom), with custom overriding built-in."""
        builtins = {t.name: t for t in self.list_builtin()}
        # Custom tools can shadow built-in names.
        for name, ct in self._custom.items():
            builtins[name] = ct.to_info()
        return sorted(builtins.values(), key=lambda t: (not t.builtin, t.name))

    def list_enabled(
        self, cwd: str | None = None,
        cancel_signal_provider: Callable[[], threading.Event] | None = None,
        container: Any = None,
    ) -> list[Any]:
        """Return the actual tool objects for all enabled tools.

        Args:
            cwd: Workspace directory to run custom (shell-command) tools
                in. Built-in shell/editor tools are swapped for sandboxed
                versions separately by the session manager once a
                workspace is resolved; custom tools have no such swap
                step, so their workspace binding happens here instead.
            cancel_signal_provider: Returns the current turn's cancellation
                event for custom commands, if the caller is a session.
        """
        auto_approve_tools()
        tools = []

        # Built-in tools.
        enabled_builtins = {t.name for t in self.list_builtin() if t.enabled}
        for t in DEFAULT_TOOLS:
            if t.__name__ in enabled_builtins:
                tools.append(t)

        # Custom tools.
        for ct in self._custom.values():
            if ct.enabled:
                tools.append(ct.to_strands_tool(
                    cwd=cwd, cancel_signal_provider=cancel_signal_provider,
                    container=container,
                ))

        return tools

    # ── custom tools CRUD ────────────────────────────────────────────────

    def get_custom(self, name: str) -> CustomTool | None:
        return self._custom.get(name)

    def add_custom(self, tool: CustomTool) -> None:
        if tool.name in {t.__name__ for t in DEFAULT_TOOLS}:
            raise ValueError(f"Tool {tool.name!r} shadows a built-in. Choose a different name.")
        if tool.name in self._custom:
            raise ValueError(f"Custom tool {tool.name!r} already exists.")
        tool.created_at = time.time()
        self._custom[tool.name] = tool
        self._save_custom()

    def update_custom(self, tool: CustomTool) -> None:
        if tool.name not in self._custom:
            raise ValueError(f"Custom tool {tool.name!r} not found.")
        self._custom[tool.name] = tool
        self._save_custom()

    def delete_custom(self, name: str) -> None:
        if name not in self._custom:
            raise ValueError(f"Custom tool {name!r} not found.")
        del self._custom[name]
        self._save_custom()

    def toggle_custom(self, name: str) -> CustomTool:
        """Toggle a custom tool's enabled state."""
        if name not in self._custom:
            raise ValueError(f"Custom tool {name!r} not found.")
        self._custom[name].enabled = not self._custom[name].enabled
        self._save_custom()
        return self._custom[name]

    def toggle_builtin(self, name: str) -> ToolInfo:
        """Toggle a built-in tool's enabled state (persisted as disabled override)."""
        if name in self._disabled_builtins:
            self._disabled_builtins.remove(name)
        else:
            self._disabled_builtins.add(name)
        self._save_disabled_builtins(self._disabled_builtins)

        return ToolInfo(name=name, builtin=True, enabled=name not in self._disabled_builtins)

    def toggle(self, name: str) -> CustomTool | ToolInfo:
        """Toggle a tool's enabled state, whether it's custom or built-in
        — the "try custom, else built-in" branching used to be
        duplicated between the web server and the TUI (found in the code
        review). The TUI's copy didn't check built-in membership before
        assuming a name was one, so toggling a genuinely nonexistent
        name there silently created a disabled-tools entry for it
        instead of raising; this version is the stricter one (matching
        the web server's previous behavior) for both callers.
        """
        if self.get_custom(name):
            return self.toggle_custom(name)
        if name in {t.__name__ for t in DEFAULT_TOOLS}:
            return self.toggle_builtin(name)
        raise ValueError(f"Tool {name!r} not found.")

    # ── persistence ──────────────────────────────────────────────────────

    def _custom_path(self) -> Path:
        return home_dir() / "tools.yaml"

    def _disabled_path(self) -> Path:
        return home_dir() / "disabled_tools.yaml"

    def _load_custom(self) -> None:
        path = self._custom_path()
        if not path.exists():
            return
        try:
            data = safe_read_yaml(path) or {}
            for name, d in data.items():
                self._custom[name] = CustomTool(
                    name=d["name"],
                    description=d.get("description", ""),
                    command=d.get("command", ""),
                    parameters=d.get("parameters", []),
                    enabled=d.get("enabled", True),
                    created_at=d.get("created_at", 0.0),
                )
        except (AttributeError, KeyError):
            pass

    def _save_custom(self) -> None:
        path = self._custom_path()
        data = {
            name: {
                "name": ct.name,
                "description": ct.description,
                "command": ct.command,
                "parameters": ct.parameters,
                "enabled": ct.enabled,
                "created_at": ct.created_at,
            }
            for name, ct in self._custom.items()
        }
        atomic_write_yaml(path, data)

    def _read_disabled_builtins(self) -> set[str]:
        path = self._disabled_path()
        if not path.exists():
            return set()
        data = safe_read_yaml(path) or {}
        if not isinstance(data, dict):
            return set()
        return set(data.get("disabled", []))

    def _save_disabled_builtins(self, disabled: set[str]) -> None:
        atomic_write_yaml(self._disabled_path(), {"disabled": sorted(disabled)})
