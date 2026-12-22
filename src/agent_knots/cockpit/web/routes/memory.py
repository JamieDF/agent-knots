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

from agent_knots.memory import conflicts as mconflicts
from agent_knots.memory import curator, graph, llm, models, search, service, upkeep
from agent_knots.memory import settings as msettings
from agent_knots.memory.store import IN_USE, KINDS, STATES, Memory, SourceIn

DAY = 86400.0


def _store() -> Any:
    from agent_knots.storage import memory_store

    return memory_store()


class EndpointIn(BaseModel):
    api: str = "tei"
    url: str = ""
    # None keeps the stored key only for the same origin; "" clears it.
    api_key: str | None = None
    model: str = ""
    allow_private: bool = False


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


class RunIn(BaseModel):
    backfill: bool = True


class CuratorTestIn(BaseModel):
    provider: str = ""


class SettleIn(BaseModel):
    outcome: str


class RenameIn(BaseModel):
    name: str


class AcceptIn(BaseModel):
    text: str | None = None


class MergeIn(BaseModel):
    into: str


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
    url = new.url.strip()
    origin = models.endpoint_origin(cur.url)
    same_origin = origin is not None and origin == models.endpoint_origin(url)
    return msettings.Endpoint(
        api=new.api if new.api in apis else apis[0], url=url,
        api_key=cur.api_key if new.api_key is None and same_origin
        else ("" if new.api_key is None else new.api_key.strip()),
        model=new.model.strip(), allow_private=new.allow_private,
    )


def _validate_endpoint(ep: msettings.Endpoint, *, required: bool = False) -> None:
    if not ep.url.strip():
        if required:
            raise HTTPException(status_code=400, detail="Endpoint URL is required")
        return
    try:
        models.validate_endpoint_url(ep.url, allow_private=ep.allow_private, api_key=ep.api_key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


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
            _validate_endpoint(s.embeddings)
        if body.reranker is not None:
            s.reranker = _merge_endpoint(s.reranker, body.reranker, msettings.RERANK_APIS)
            _validate_endpoint(s.reranker)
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
        _validate_endpoint(ep, required=True)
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
        return {**store.counts(), "open_conflicts": len(store.conflicts("open")),
                "last_30_days": store.usage_since(time.time() - 30 * DAY)}

    # ── browse and search ────────────────────────────────────────────────

    @router.get("/api/memory")
    async def list_memories(
        q: str = Query(""), kind: str = Query(""), workspace: str | None = Query(None),
        state: str = Query(""), approved: str = Query(""), sort: str = Query("used"),
        limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0),
        origin: bool = Query(False),
    ):
        states = tuple(x for x in state.split(",") if x in STATES) or None
        appr = {"true": True, "false": False}.get(approved)
        store = _store()
        if q.strip():
            res = await asyncio.to_thread(
                search.search, store, q, workspace=workspace, limit=limit, cutoff=0.0,
                states=states or (*IN_USE, "held", "archived"), diversify=False,
            )
            hits = [h for h in res.hits if (not kind or h.memory.kind == kind)
                    and (appr is None or h.memory.approved == appr)]
            # The cut-off hints are held to: the reranker's when it scored.
            s = msettings.load()
            cutoff = s.hints.rerank_cutoff if res.mode.endswith("+rerank") else s.hints.cutoff
            return {"mode": res.mode, "note": res.note, "cutoff": cutoff,
                    "hits": [h.to_dict() for h in hits]}
        items, total = store.list(states=states or (*IN_USE, "held"), kind=kind,
                                  workspace=workspace, approved=appr, sort=sort,
                                  limit=limit, offset=offset)
        out = [m.to_dict() for m in items]
        if origin:
            # Where each was first seen, for the Unapproved view.
            for d in out:
                srcs = store.sources(d["id"])
                first = next((x for x in srcs if x.kind == "first"), srcs[-1] if srcs else None)
                d["origin"] = asdict(first) if first else None
        return {"items": out, "total": total}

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

    # ── curator ──────────────────────────────────────────────────────────

    @router.get("/api/memory/curator")
    async def curator_status():
        return await asyncio.to_thread(curator.status)

    @router.post("/api/memory/curator/run")
    async def curator_run(body: RunIn):
        if llm.provider_for(msettings.load().curator.provider) is None:
            raise HTTPException(status_code=400,
                                detail="No chat model is set up for the curator. Add one in Settings → Models.")
        started = await curator.run_soon(body.backfill)
        return {"started": started, **(await asyncio.to_thread(curator.status))}

    @router.post("/api/memory/curator/stop")
    async def curator_stop():
        return {"stopping": curator.stop()}

    @router.post("/api/memory/curator/test")
    async def curator_test(body: CuratorTestIn):
        return asdict(await asyncio.to_thread(llm.probe, body.provider))

    # ── upkeep: tidy, prompt review, map, export ─────────────────────────

    @router.post("/api/memory/tidy/run")
    async def tidy_run():
        out = await asyncio.to_thread(upkeep.tidy)
        return out or {"detail": "Nothing needed tidying."}

    @router.post("/api/memory/review/run")
    async def review_run():
        if llm.provider_for(msettings.load().curator.provider) is None:
            raise HTTPException(status_code=400, detail="No chat model is set up. Add one in Settings → Models.")
        out = await asyncio.to_thread(upkeep.review)
        return out or {"detail": "Nothing to suggest."}

    @router.get("/api/memory/suggestions")
    async def list_suggestions():
        store = _store()
        out = []
        for s in upkeep.suggestions("open"):
            mems = store.get_many(s.get("memory_ids", []))
            out.append({**s, "memories": [m.to_dict() for m in mems.values()]})
        return {"suggestions": out}

    @router.post("/api/memory/suggestions/{suggestion_id}/accept")
    async def accept_suggestion(suggestion_id: str, body: AcceptIn):
        try:
            return await asyncio.to_thread(upkeep.accept, suggestion_id, body.text)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="No open suggestion with that id") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/api/memory/suggestions/{suggestion_id}/dismiss")
    async def dismiss_suggestion(suggestion_id: str):
        try:
            return upkeep.dismiss(suggestion_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="No open suggestion with that id") from exc

    @router.get("/api/memory/map")
    async def memory_map():
        return await asyncio.to_thread(upkeep.memory_map)

    @router.get("/api/memory/export")
    async def export_memories():
        from fastapi.responses import JSONResponse
        data = await asyncio.to_thread(upkeep.export)
        return JSONResponse(data, headers={
            "Content-Disposition": 'attachment; filename="agent-knots-memories.json"'})

    @router.post("/api/memory/import")
    async def import_memories(body: dict[str, Any]):
        try:
            return await asyncio.to_thread(upkeep.import_, body)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ── knowledge graph ──────────────────────────────────────────────────

    @router.get("/api/memory/graph")
    async def graph_view(center: str = Query(""), limit: int = Query(14, ge=2, le=200)):
        return graph.neighbourhood(_store(), center or None, limit)

    @router.get("/api/memory/entities")
    async def list_entities(q: str = Query(""), limit: int = Query(200, ge=1, le=1000)):
        return {"entities": graph.list_entities(_store(), q, limit)}

    @router.get("/api/memory/entities/{entity_id}")
    async def get_entity(entity_id: str):
        d = graph.detail(_store(), entity_id)
        if d is None:
            raise HTTPException(status_code=404, detail="No such entity")
        return d

    @router.post("/api/memory/entities/{entity_id}/merge")
    async def merge_entity(entity_id: str, body: MergeIn):
        store = _store()
        target = graph.find(store, body.into)
        if target is None:
            raise HTTPException(status_code=404, detail=f"No entity called {body.into!r}")
        try:
            e = graph.merge(store, entity_id, target.id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="No such entity") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"entity": asdict(e)}

    @router.post("/api/memory/entities/{entity_id}/rename")
    async def rename_entity(entity_id: str, body: RenameIn):
        try:
            return {"entity": asdict(graph.rename(_store(), entity_id, body.name))}
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="No such entity") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ── review: unapproved, conflicts, activity ──────────────────────────

    @router.post("/api/memory/approve-all")
    async def approve_all():
        store = _store()
        items, _ = store.list(states=(*IN_USE, "held"), approved=False, limit=10000)
        for m in items:
            store.approve(m.id)
        return {"approved": len(items)}

    @router.get("/api/memory/conflicts")
    async def list_conflicts():
        store = _store()
        out = []
        for c in store.conflicts("open"):
            old, new = store.get(c.old_id), store.get(c.new_id)
            if old is None or new is None:
                continue
            first = store.sources(new.id)
            out.append({"conflict": c.to_dict(), "old": old.to_dict(), "new": new.to_dict(),
                        "new_source": asdict(first[0]) if first else None})
        return {"conflicts": out}

    @router.post("/api/memory/conflicts/{conflict_id}/settle")
    async def settle_conflict(conflict_id: int, body: SettleIn):
        store = _store()
        c = store.conflict(conflict_id)
        if c is None or c.state != "open":
            raise HTTPException(status_code=404, detail="No open conflict with that id")
        if body.outcome not in ("keep_old", "take_new", "both"):
            raise HTTPException(status_code=400, detail="outcome must be keep_old, take_new or both")
        undo = mconflicts.settle(store, c, body.outcome)
        label = {"keep_old": "kept the old way", "take_new": "took the new way",
                 "both": "kept both, for different cases"}[body.outcome]
        keep = c.old_id if body.outcome != "take_new" else c.new_id
        m = store.get(keep)
        store.log_activity("you", f"You settled a conflict: {label}", f"{c.old_id} and {c.new_id}",
                           [{"memory_id": keep, "hint": m.hint if m else "", "outcome": body.outcome}],
                           undo)
        return {"ok": True}

    @router.get("/api/memory/activity")
    async def activity(limit: int = Query(50, ge=1, le=200)):
        store = _store()
        since = time.time() - 30 * DAY
        rows = store._conn.execute(
            "SELECT memory_id, SUM(how = 'hinted') AS h, SUM(how = 'opened') AS o FROM memory_uses "
            "WHERE ts >= ? AND how IN ('hinted', 'opened') "
            "GROUP BY memory_id ORDER BY h DESC LIMIT 12", (since,)).fetchall()
        mems = store.get_many([r["memory_id"] for r in rows])
        per = [{"memory": mems[r["memory_id"]].to_dict(), "hinted": int(r["h"] or 0),
                "opened": int(r["o"] or 0)} for r in rows if r["memory_id"] in mems]
        return {"activity": store.activity(limit), "last_30_days": store.usage_since(since),
                "per_memory": per}

    @router.post("/api/memory/activity/{activity_id}/undo")
    async def undo_activity(activity_id: int):
        store = _store()
        steps = store.activity_undo(activity_id)
        if steps is None:
            raise HTTPException(status_code=404, detail="Nothing to undo there")
        await asyncio.to_thread(mconflicts.apply_undo, store, steps)
        store.mark_undone(activity_id)
        return {"ok": True}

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
            "conflicts": [{**c.to_dict(), "other": o.to_dict()} for c in store.conflicts_for(memory_id)
                          if (o := store.get(c.new_id if c.old_id == memory_id else c.old_id))],
            "about": [asdict(e) for r in store._conn.execute(
                "SELECT entity_id FROM memory_entities WHERE memory_id = ?", (memory_id,))
                if (e := graph.get(store, r[0]))],
        }

    @router.post("/api/memory/{memory_id}/merge")
    async def merge_memory(memory_id: str, body: MergeIn):
        """Fold this memory into another: its sources back the other one
        up, and it's marked replaced by it."""
        store = _store()
        m = _memory_or_404(memory_id)
        target = _memory_or_404(body.into.strip())
        if target.id == m.id:
            raise HTTPException(status_code=400, detail="Pick a different memory to merge into")
        for src in store.sources(m.id):
            if src.session_id:
                store.reinforce(target.id, src, delta=0.04)
            else:
                store.add_source(target.id, src)
        undo = [{"op": "fields", "id": m.id, "state": m.state, "superseded_by": m.superseded_by,
                 "superseded_at": m.superseded_at, "reason": m.reason}]
        store.supersede(m.id, target.id, f"Merged into {target.id}.")
        store.log_activity("you", f"You merged {m.id} into {target.id}", m.hint,
                           [{"memory_id": target.id, "hint": target.hint, "outcome": "merged"}], undo)
        return {"memory": (store.get(target.id) or target).to_dict()}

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
