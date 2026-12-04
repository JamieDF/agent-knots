"""Memory routes: the Memory page (browse, search, edit, approve) and
Settings → Memory (endpoints, schedules, approval, hints)."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from agent_knots.memory import models, search, service
from agent_knots.memory import settings as msettings
from agent_knots.memory.store import IN_USE, KINDS, STATES, Memory, SourceIn

DAY = 86400.0


def _store() -> Any:
    from agent_knots.storage import memory_store

    return memory_store()


class EndpointIn(BaseModel):
    api: str = "tei"
    url: str = ""
    # None keeps the stored key; "" clears it.
    api_key: str | None = None
    model: str = ""


class SettingsIn(BaseModel):
    enabled: bool | None = None
    embeddings: EndpointIn | None = None
    reranker: EndpointIn | None = None
    rerank_cap_tokens: int | None = None
    curator: dict[str, Any] | None = None
    approval: dict[str, str] | None = None
    hints: dict[str, Any] | None = None
    upkeep: dict[str, Any] | None = None


class TestIn(BaseModel):
    job: str
    endpoint: EndpointIn


class MemoryIn(BaseModel):
    hint: str
    summary: str = ""
    points: list[str] = []
    kind: str = "fact"
    scope: str = ""


class MemoryEdit(BaseModel):
    hint: str | None = None
    summary: str | None = None
    points: list[str] | None = None
    kind: str | None = None
    scope: str | None = None


class PinIn(BaseModel):
    pinned: bool = True


class RestoreIn(BaseModel):
    version_id: int


def _settings_out(s: msettings.MemorySettings) -> dict[str, Any]:
    d = s.to_dict()
    for job in ("embeddings", "reranker"):
        d[job]["has_key"] = bool(d[job].pop("api_key"))
    return d


def _merge_endpoint(cur: msettings.Endpoint, new: EndpointIn, apis: tuple[str, ...]) -> msettings.Endpoint:
    return msettings.Endpoint(
        api=new.api if new.api in apis else apis[0], url=new.url.strip(),
        api_key=cur.api_key if new.api_key is None else new.api_key.strip(),
        model=new.model.strip(),
    )


def _session_labels(ids: list[str]) -> dict[str, dict[str, str]]:
    """Session id -> its name and task, from the sessions table."""
    if not ids:
        return {}
    from agent_knots.config import db_path
    from agent_knots.storage.db import get_connection

    conn = get_connection(db_path())
    marks = ",".join("?" * len(ids))
    out: dict[str, dict[str, str]] = {}
    for r in conn.execute(f"SELECT id, task_id, data FROM sessions WHERE id IN ({marks})", ids):
        try:
            data = json.loads(r["data"])
        except (TypeError, ValueError):
            data = {}
        out[r["id"]] = {"name": str(data.get("name", "")), "task_id": r["task_id"] or ""}
    return out


def _memory_or_404(memory_id: str) -> Memory:
    m = _store().get(memory_id)
    if m is None:
        raise HTTPException(status_code=404, detail="Memory not found")
    return m


def create_router() -> APIRouter:
    router = APIRouter()

    # ── settings ─────────────────────────────────────────────────────────

    @router.get("/api/memory/settings")
    async def get_settings():
        return _settings_out(msettings.load())

    @router.put("/api/memory/settings")
    async def put_settings(body: SettingsIn):
        s = msettings.load()
        if body.enabled is not None:
            s.enabled = body.enabled
        if body.embeddings is not None:
            s.embeddings = _merge_endpoint(s.embeddings, body.embeddings, msettings.EMBED_APIS)
        if body.reranker is not None:
            s.reranker = _merge_endpoint(s.reranker, body.reranker, msettings.RERANK_APIS)
        d = s.to_dict()
        for key in ("curator", "approval", "hints", "upkeep"):
            val = getattr(body, key)
            if val is not None:
                d[key] = {**d[key], **val}
        if body.rerank_cap_tokens is not None:
            d["rerank_cap_tokens"] = body.rerank_cap_tokens
        s = msettings.from_dict(d)
        msettings.save(s)
        return _settings_out(s)

    @router.post("/api/memory/test")
    async def test_endpoint(body: TestIn):
        if body.job not in ("embeddings", "reranker"):
            raise HTTPException(status_code=400, detail="job must be embeddings or reranker")
        stored = getattr(msettings.load(), body.job)
        apis = msettings.EMBED_APIS if body.job == "embeddings" else msettings.RERANK_APIS
        ep = _merge_endpoint(stored, body.endpoint, apis)
        r = await asyncio.to_thread(models.probe, body.job, ep)
        return asdict(r)

    @router.post("/api/memory/reembed")
    async def reembed():
        s = msettings.load()
        if not s.embeddings.configured:
            raise HTTPException(status_code=400, detail="Set an embedding endpoint first")
        try:
            n = await asyncio.to_thread(search.embed_missing, _store(), s, 32, 100000)
        except models.ModelError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"embedded": n}

    # ── overview ─────────────────────────────────────────────────────────

    @router.get("/api/memory/stats")
    async def stats():
        store = _store()
        return {**store.counts(), "last_30_days": store.usage_since(time.time() - 30 * DAY)}

    # ── browse and search ────────────────────────────────────────────────

    @router.get("/api/memory")
    async def list_memories(
        q: str = Query(""), kind: str = Query(""), workspace: str | None = Query(None),
        state: str = Query(""), approved: str = Query(""), sort: str = Query("used"),
        limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0),
    ):
        states = tuple(x for x in state.split(",") if x in STATES) or None
        appr = {"true": True, "false": False}.get(approved)
        store = _store()
        if q.strip():
            res = await asyncio.to_thread(
                search.search, store, q, workspace=workspace, limit=limit, cutoff=0.0,
                states=states or (*IN_USE, "held", "archived"), diversify=False,
            )
            cutoff = msettings.load().hints.cutoff
            hits = [h for h in res.hits if (not kind or h.memory.kind == kind)
                    and (appr is None or h.memory.approved == appr)]
            return {"mode": res.mode, "note": res.note, "cutoff": cutoff,
                    "hits": [h.to_dict() for h in hits]}
        items, total = store.list(states=states or (*IN_USE, "held"), kind=kind,
                                  workspace=workspace, approved=appr, sort=sort,
                                  limit=limit, offset=offset)
        return {"items": [m.to_dict() for m in items], "total": total}

    @router.post("/api/memory")
    async def add_memory(body: MemoryIn):
        try:
            saved = await asyncio.to_thread(
                service.save, _store(), hint=body.hint, summary=body.summary, points=body.points,
                kind=body.kind if body.kind in KINDS else "fact", scope=body.scope,
                source=SourceIn(who="you", label="Added on the Memory page"), saved_by="you",
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"memory": saved.memory.to_dict(), "outcome": saved.outcome}

    @router.get("/api/memory/{memory_id}")
    async def get_memory(memory_id: str):
        store = _store()
        m = _memory_or_404(memory_id)
        sources = store.sources(memory_id)
        uses = store.uses(memory_id)
        labels = _session_labels(list({u["session_id"] for u in uses}
                                      | {s.session_id for s in sources if s.session_id}))
        return {
            "memory": m.to_dict(),
            "sources": [{**asdict(s), "session_name": labels.get(s.session_id, {}).get("name", "")}
                        for s in sources],
            "source_count": m.evidence,
            "versions": [asdict(v) for v in store.versions(memory_id)],
            "uses": [{**u, "session_name": labels.get(u["session_id"], {}).get("name", "")}
                     for u in uses],
            "superseded_by": (store.get(m.superseded_by).to_dict()
                              if m.superseded_by and store.get(m.superseded_by) else None),
        }

    @router.put("/api/memory/{memory_id}")
    async def edit_memory(memory_id: str, body: MemoryEdit):
        _memory_or_404(memory_id)
        text_changes = body.hint is not None or body.summary is not None or body.points is not None
        vec, model = (None, "")
        if text_changes:
            cur = _store().get(memory_id)
            text = "\n".join([body.hint if body.hint is not None else cur.hint,
                              body.summary if body.summary is not None else cur.summary,
                              *(body.points if body.points is not None else cur.points)])
            vec, model = await asyncio.to_thread(search.embedding_for, text)
        try:
            m = _store().update_text(memory_id, hint=body.hint, summary=body.summary,
                                     points=body.points, kind=body.kind, scope=body.scope,
                                     how="edit", embedding=vec, embed_model=model)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"memory": m.to_dict()}

    @router.delete("/api/memory/{memory_id}")
    async def delete_memory(memory_id: str):
        try:
            _store().delete(memory_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="Memory not found") from exc
        return {"status": "ok"}

    @router.post("/api/memory/{memory_id}/approve")
    async def approve(memory_id: str):
        _memory_or_404(memory_id)
        return {"memory": _store().approve(memory_id).to_dict()}

    @router.post("/api/memory/{memory_id}/archive")
    async def archive(memory_id: str):
        _memory_or_404(memory_id)
        return {"memory": _store().set_state(memory_id, "archived", "Archived by you").to_dict()}

    @router.post("/api/memory/{memory_id}/unarchive")
    async def unarchive(memory_id: str):
        _memory_or_404(memory_id)
        return {"memory": _store().set_state(memory_id, "active", "").to_dict()}

    @router.post("/api/memory/{memory_id}/pin")
    async def pin(memory_id: str, body: PinIn):
        _memory_or_404(memory_id)
        return {"memory": _store().set_pinned(memory_id, body.pinned).to_dict()}

    @router.post("/api/memory/{memory_id}/restore")
    async def restore(memory_id: str, body: RestoreIn):
        _memory_or_404(memory_id)
        try:
            m = _store().restore(memory_id, body.version_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="Version not found") from exc
        vec, model = await asyncio.to_thread(search.embedding_for, m.text())
        if vec is not None:
            _store().set_embedding(memory_id, vec, model)
        return {"memory": m.to_dict()}

    return router
