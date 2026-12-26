"""Settings → Runs (tool output, command timeout, compaction), per-model
context size and prices (Settings → Models), and run metrics."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from agent_knots import metrics, runs


class SettingsIn(BaseModel):
    values: dict[str, Any]


def _models_in_use() -> dict[str, dict[str, Any]]:
    """Every model a provider or workflow role points at, plus any with
    settings saved, keyed by bare model id, with how to reach it."""
    from agent_knots.cockpit.web.routes.models import _model_label, configured_providers

    out: dict[str, dict[str, Any]] = {}

    def add(model: str, provider: dict | None) -> None:
        mid = runs.bare_model(model)
        if not mid:
            return
        row = out.setdefault(mid, {"model": mid, "label": _model_label(mid), "providers": [],
                                   "_reach": None})
        if provider is not None:
            row["providers"].append(provider["name"])
            row["_reach"] = row["_reach"] or (provider.get("base_url"), provider.get("api_key", ""))

    providers = configured_providers()
    by_name = {p["name"]: p for p in providers}
    for p in providers:
        add(p["model"], p)
    from agent_knots import settings as app_settings

    s = app_settings.load()
    default_p = providers[0] if providers else None
    if s.lead_model:
        add(s.lead_model, by_name.get(s.lead_provider or "") or default_p)
    if s.agent_model:
        add(s.agent_model, by_name.get(s.agent_provider or "") or default_p)
    try:
        from agent_knots.workflows.store import WorkflowStore

        for wf in WorkflowStore().list():
            for r in wf.roles:
                if r.model:
                    add(r.model, by_name.get(r.provider or "") or default_p)
    except Exception:
        pass
    for mid in runs.load().models:
        add(mid, None)
    return out


def create_router() -> APIRouter:
    router = APIRouter()

    @router.get("/api/runs/settings")
    async def get_settings():
        return runs.load().to_dict()

    @router.put("/api/runs/settings")
    async def put_settings(body: SettingsIn):
        d = runs.load().to_dict()
        for k, v in body.values.items():
            if k == "models" and isinstance(v, dict):
                # {model: {...fields}} merges; {model: null} forgets it.
                for mid, info in v.items():
                    mid = runs.bare_model(str(mid))
                    if info is None:
                        d["models"].pop(mid, None)
                    elif isinstance(info, dict):
                        d["models"][mid] = {**d["models"].get(mid, {}), **info}
            elif k in d and k != "models":
                d[k] = v
        s = runs.from_dict(d)
        runs.save(s)
        return s.to_dict()

    @router.get("/api/runs/models")
    async def models():
        """Each model with its context size: set here, reported by its
        server, or the default, and its prices."""
        rs = runs.load()
        rows = _models_in_use()

        async def describe(row: dict[str, Any]) -> dict[str, Any]:
            reach = row.pop("_reach")
            reported = 0
            if reach:
                reported = await asyncio.to_thread(runs.reported_context, reach[0], reach[1], row["model"])
            info = rs.model(row["model"])
            effective, source = (
                (info.context_tokens, "set") if info.context_tokens
                else (reported, "reported") if reported
                else (rs.default_context_tokens, "default")
            )
            return {**row, "context_tokens": info.context_tokens, "reported_tokens": reported,
                    "effective_tokens": effective, "source": source,
                    "input_price": info.input_price, "output_price": info.output_price,
                    "cached_price": info.cached_price}

        described = await asyncio.gather(*(describe(r) for r in rows.values()))
        return {"models": list(described), "default_context_tokens": rs.default_context_tokens}

    @router.get("/api/metrics")
    async def get_metrics(days: float = 1.0, group: str = "role", session_id: str = ""):
        since = time.time() - max(0.01, min(days, 90.0)) * 86400
        return await asyncio.to_thread(metrics.summary, since, group, session_id)

    return router
