"""Opt-in ModelRouter spike. Session provider selection is unchanged."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from strands.models.routing.router import ModelRouter


def build_failover_router(models: Sequence[Any], *, max_switches: int | None = None) -> ModelRouter:
    """Build an ordered failover router for an explicit comparison run."""
    if len(models) < 2:
        raise ValueError("Failover needs a primary and at least one fallback model")
    return ModelRouter(models, max_switches=max_switches)


def comparable_context_windows(models: Sequence[Any]) -> bool:
    """Whether every candidate has the same known context window."""
    windows = [getattr(model, "context_window_limit", None) for model in models]
    return bool(windows) and all(
        window is not None and window == windows[0] for window in windows
    )
