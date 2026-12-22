"""Knowledge routes: the Knowledge page (knowledge bases, sources,
documents, attachments, Unapproved, search tester) and Settings →
Knowledge."""

from __future__ import annotations

import asyncio
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from agent_knots.knowledge import ingest, sources, tools
from agent_knots.knowledge import settings as ksettings
from agent_knots.knowledge.search import search
from agent_knots.knowledge.store import (
    ADDITIONS,
    MODES,
    SOURCE_KINDS,
    TARGETS,
    Attachment,
    KnowledgeBase,
    KnowledgeStore,
)

DAY = 86400.0
MAX_UPLOAD = 50 * 1024 * 1024


def _store() -> KnowledgeStore:
    from agent_knots.storage import knowledge_store

    return knowledge_store()


class SourceIn(BaseModel):
    kind: str
    location: str = ""
    options: dict[str, Any] = {}


class AttachmentIn(BaseModel):
    target: str
    workspace: str = ""
    role: str = ""
    mode: str = "hints"


class KbIn(BaseModel):
    name: str
    description: str = ""
    agent_additions: str = "hold"
    sources: list[SourceIn] = []
    attachments: list[AttachmentIn] = []


class KbPatch(BaseModel):
    name: str | None = None
    description: str | None = None
    enabled: bool | None = None
    agent_additions: str | None = None


class NoteIn(BaseModel):
    title: str
    text: str
    about: str = ""


class NotePatch(BaseModel):
    title: str | None = None
    text: str | None = None


class RejectIn(BaseModel):
    reason: str = ""


class SettingsIn(BaseModel):
    values: dict[str, Any]


class TestIn(BaseModel):
    provider: str = ""


def _kb_out(store: KnowledgeStore, kb: KnowledgeBase, *, full: bool = False) -> dict[str, Any]:
    out = {
        **kb.to_dict(),
        "counts": store.counts(kb.id),
        "sources": [s.to_dict() for s in store.sources(kb.id) if s.kind != "agent"],
        "attachments": [a.to_dict() for a in store.attachments(kb.id)],
        "status": ingest.status(kb.id),
        "uses_30d": store.uses(kb.id, time.time() - 30 * DAY),
    }
    for s in out["sources"]:
        s.pop("state", None)
    if full:
        out["activity"] = store.activity(kb.id, 30)
    return out


def _need_kb(kb_id: str) -> KnowledgeBase:
    kb = _store().get_kb(kb_id)
    if kb is None:
        raise HTTPException(status_code=404, detail="No such knowledge base")
    return kb


def _check_source(body: SourceIn) -> None:
    if body.kind not in SOURCE_KINDS or body.kind == "agent":
        raise HTTPException(status_code=400, detail="kind must be folder, repo_path, url or upload")
    if body.kind == "folder" and not body.location.strip():
        raise HTTPException(status_code=400, detail="Pick a folder")
    if body.kind == "url" and not body.location.strip().startswith(("http://", "https://")):
        raise HTTPException(
            status_code=400, detail="A web source needs an http:// or https:// address"
        )
    if body.kind == "repo_path" and not str(body.options.get("workspace") or ""):
        raise HTTPException(status_code=400, detail="Pick a workspace")


def _attachments(kb_id: str, items: list[AttachmentIn]) -> list[Attachment]:
    try:
        return _store().set_attachments(
            kb_id, [Attachment(kb_id=kb_id, **a.model_dump()) for a in items]
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _doc_id(kb_id: str, d: str) -> str:
    return d if d.startswith(f"{kb_id}/") else f"{kb_id}/{d}"


def create_router() -> APIRouter:
    router = APIRouter()

    # ── settings ─────────────────────────────────────────────────────────

    @router.get("/api/knowledge/settings")
    async def get_settings():
        return ksettings.load().to_dict()

    @router.put("/api/knowledge/settings")
    async def put_settings(body: SettingsIn):
        d = ksettings.load().to_dict()
        for k, v in body.values.items():
            if k == "hints" and isinstance(v, dict):
                d["hints"] = {**d["hints"], **v}
            elif k in d:
                d[k] = v
        s = ksettings.from_dict(d)
        ksettings.save(s)
        return s.to_dict()

    @router.post("/api/knowledge/settings/test-summary")
    async def test_summary(body: TestIn):
        from agent_knots.memory import llm
        from agent_knots.memory.settings import load as load_memory

        name = body.provider or load_memory().curator.provider
        r = await asyncio.to_thread(llm.probe, name)
        return {"ok": r.ok, "ms": r.ms, "detail": r.detail}

    @router.get("/api/knowledge/targets")
    async def targets():
        """Workspaces and workflow roles, for the attachment pickers."""
        from agent_knots.storage import project_store
        from agent_knots.workflows.store import WorkflowStore

        roles: dict[str, str] = {}
        for wf in WorkflowStore().list():
            for r in wf.roles:
                roles.setdefault(r.key, r.name)
        return {
            "workspaces": [
                {"id": p.id, "name": p.name}
                for p in project_store().list()
                if not getattr(p, "archived", False)
            ],
            "roles": [{"key": k, "name": n} for k, n in roles.items()],
        }

    # ── knowledge bases ──────────────────────────────────────────────────

    @router.get("/api/knowledge")
    async def list_kbs():
        store = _store()
        return {
            "knowledge_bases": [_kb_out(store, kb) for kb in store.list_kbs()],
            "unapproved": store.held_total(),
        }

    @router.post("/api/knowledge")
    async def create_kb(body: KbIn):
        if body.agent_additions not in ADDITIONS:
            raise HTTPException(status_code=400, detail="agent_additions must be off, hold or use")
        for s in body.sources:
            _check_source(s)
        store = _store()
        try:
            kb = store.create_kb(body.name, body.description, body.agent_additions)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        for s in body.sources:
            store.add_source(kb.id, s.kind, s.location.strip(), s.options)
        _attachments(kb.id, body.attachments)
        store.log(kb.id, "created", f"Created “{kb.name}”")
        if body.sources:
            ingest.queue(kb.id)
        return _kb_out(store, kb, full=True)

    @router.get("/api/knowledge/unapproved")
    async def unapproved():
        store = _store()
        docs, total = store.documents(None, state="held", limit=200)
        names = {kb.id: kb.name for kb in store.list_kbs()}
        return {
            "documents": [
                {
                    **d.to_dict(),
                    "kb_name": names.get(d.kb_id, d.kb_id),
                    "text": store.document_body(d.id) or "",
                }
                for d in docs
            ],
            "total": total,
        }

    @router.get("/api/knowledge/{kb_id}")
    async def get_kb(kb_id: str):
        return _kb_out(_store(), _need_kb(kb_id), full=True)

    @router.put("/api/knowledge/{kb_id}")
    async def update_kb(kb_id: str, body: KbPatch):
        _need_kb(kb_id)
        try:
            kb = _store().update_kb(kb_id, **body.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _kb_out(_store(), kb, full=True)

    @router.delete("/api/knowledge/{kb_id}")
    async def delete_kb(kb_id: str):
        _need_kb(kb_id)
        _store().delete_kb(kb_id)
        shutil.rmtree(sources.uploads_dir(kb_id), ignore_errors=True)
        return {"ok": True}

    @router.post("/api/knowledge/{kb_id}/index")
    async def index(kb_id: str):
        _need_kb(kb_id)
        ingest.queue(kb_id)
        return ingest.status(kb_id)

    @router.get("/api/knowledge/{kb_id}/status")
    async def status(kb_id: str):
        _need_kb(kb_id)
        return {**ingest.status(kb_id), "counts": _store().counts(kb_id)}

    # ── sources and attachments ──────────────────────────────────────────

    @router.post("/api/knowledge/{kb_id}/sources")
    async def add_source(kb_id: str, body: SourceIn):
        _need_kb(kb_id)
        _check_source(body)
        if body.kind == "upload":
            existing = [s for s in _store().sources(kb_id) if s.kind == "upload"]
            if existing:
                return existing[0].to_dict()
        src = _store().add_source(kb_id, body.kind, body.location.strip(), body.options)
        _store().log(kb_id, "source", f"Added source {src.location or src.kind}")
        ingest.queue(kb_id)
        return src.to_dict()

    @router.delete("/api/knowledge/{kb_id}/sources/{sid}")
    async def delete_source(kb_id: str, sid: str):
        _need_kb(kb_id)
        src = _store().get_source(f"{kb_id}/{sid}")
        if src is None or src.kind == "agent":
            raise HTTPException(status_code=404, detail="No such source")
        _store().delete_source(src.id)
        if src.kind == "upload":
            shutil.rmtree(sources.uploads_dir(kb_id), ignore_errors=True)
        _store().log(kb_id, "source", f"Removed source {src.location or src.kind}")
        return {"ok": True}

    @router.put("/api/knowledge/{kb_id}/attachments")
    async def put_attachments(kb_id: str, body: list[AttachmentIn]):
        _need_kb(kb_id)
        for a in body:
            if a.target not in TARGETS or a.mode not in MODES:
                raise HTTPException(status_code=400, detail="Unknown target or mode")
        return [a.to_dict() for a in _attachments(kb_id, body)]

    @router.post("/api/knowledge/{kb_id}/upload")
    async def upload(kb_id: str, request: Request, name: str = Query(...)):
        _need_kb(kb_id)
        safe = sources.safe_upload_name(name)
        from agent_knots.knowledge.extract import kind_for

        if not kind_for(safe):
            raise HTTPException(
                status_code=400,
                detail="That file type isn't supported: use Markdown, text, "
                "HTML, PDF or source code",
            )
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                declared_length = int(content_length)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="Invalid Content-Length") from exc
            if declared_length < 0:
                raise HTTPException(status_code=400, detail="Invalid Content-Length")
            if declared_length > MAX_UPLOAD:
                raise HTTPException(status_code=413, detail="Files over 50 MB can't be uploaded")
        upload_dir = sources.uploads_dir(kb_id)
        temp_path: Path | None = None
        size = 0
        try:
            with tempfile.NamedTemporaryFile(
                dir=upload_dir, prefix=".upload-", delete=False
            ) as temp:
                temp_path = Path(temp.name)
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_UPLOAD:
                        raise HTTPException(
                            status_code=413, detail="Files over 50 MB can't be uploaded"
                        )
                    temp.write(chunk)
            if not size:
                raise HTTPException(status_code=400, detail="The file is empty")
            temp_path.replace(upload_dir / safe)
            temp_path = None
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
        store = _store()
        if not any(s.kind == "upload" for s in store.sources(kb_id)):
            store.add_source(kb_id, "upload", "Uploads")
        store.log(kb_id, "upload", f"Uploaded {safe}")
        ingest.queue(kb_id)
        return {"name": safe, "bytes": size}

    # ── documents ────────────────────────────────────────────────────────

    @router.get("/api/knowledge/{kb_id}/documents")
    async def documents(
        kb_id: str, state: str = "", q: str = "", limit: int = 100, offset: int = 0
    ):
        _need_kb(kb_id)
        docs, total = _store().documents(
            kb_id,
            state=state or None,
            query=q,
            limit=max(1, min(500, limit)),
            offset=max(0, offset),
        )
        kinds = {s.id: s.kind for s in _store().sources(kb_id)}
        return {
            "documents": [{**d.to_dict(), "source_kind": kinds.get(d.source_id, "")} for d in docs],
            "total": total,
        }

    @router.get("/api/knowledge/{kb_id}/documents/{d}")
    async def document(kb_id: str, d: str):
        store = _store()
        doc = store.get_document(_doc_id(kb_id, d))
        if doc is None or doc.kb_id != kb_id:
            raise HTTPException(status_code=404, detail="No such document")
        src = store.get_source(doc.source_id)
        return {
            **doc.to_dict(),
            "source_kind": src.kind if src else "",
            "where": tools.where_from(store, doc),
            "chunks": [c.to_dict() for c in store.chunks_of(doc.id)],
            "notes": [n.to_dict() for n in store.corrections_for(doc.id)],
            "text": store.document_body(doc.id) or "",
        }

    @router.delete("/api/knowledge/{kb_id}/documents/{d}")
    async def delete_document(kb_id: str, d: str):
        store = _store()
        doc = store.get_document(_doc_id(kb_id, d))
        if doc is None or doc.kb_id != kb_id:
            raise HTTPException(status_code=404, detail="No such document")
        src = store.get_source(doc.source_id)
        if src is not None and src.kind in ("folder", "repo_path", "url"):
            raise HTTPException(
                status_code=400,
                detail="This document comes from a source and would come back on "
                "the next refresh. Ignore it in the source instead.",
            )
        if src is not None and src.kind == "upload":
            (sources.uploads_dir(kb_id) / doc.path).unlink(missing_ok=True)
        store.delete_document(doc.id)
        store.log(kb_id, "delete", f"Deleted “{doc.title}”")
        return {"ok": True}

    @router.post("/api/knowledge/{kb_id}/notes")
    async def add_note(kb_id: str, body: NoteIn):
        _need_kb(kb_id)
        r = await asyncio.to_thread(
            tools.add_note, kb_id, body.title, body.text, about=body.about, by_user=True
        )
        if not r.ok:
            raise HTTPException(status_code=400, detail=r.message)
        assert r.document is not None
        return r.document.to_dict()

    @router.put("/api/knowledge/{kb_id}/documents/{d}")
    async def edit_note(kb_id: str, d: str, body: NotePatch):
        """Edit an agent note (typically before approving it)."""
        store = _store()
        doc = store.get_document(_doc_id(kb_id, d))
        src = store.get_source(doc.source_id) if doc else None
        if doc is None or src is None or src.kind != "agent":
            raise HTTPException(status_code=400, detail="Only notes can be edited here")
        title = body.title if body.title is not None else doc.title
        text = body.text if body.text is not None else (store.document_body(doc.id) or "")
        limits = ksettings.load()
        if len(text.encode()) > tools.note_limit_bytes(limits):
            raise HTTPException(
                status_code=400,
                detail=f"That's too long: notes are limited to {limits.max_file_mb} MB.",
            )

        def save() -> Any:
            import hashlib

            from agent_knots.knowledge import extract
            from agent_knots.knowledge.ingest import make_chunks

            parsed = extract.extract("note.md", text.encode())
            secs = parsed.sections if parsed and parsed.sections else [extract.Section("", text)]
            chunks = make_chunks(title, extract.Extracted(title, secs), ksettings.load())
            return store.save_document(
                kb_id,
                doc.source_id,
                doc.path,
                title=title,
                content_hash=hashlib.sha256(text.encode()).hexdigest(),
                chunks=chunks,
                doc_id=doc.id,
                body=text,
                modified_at=time.time(),
            )

        saved = await asyncio.to_thread(save)
        store.log(kb_id, "note", f"Edited “{saved.title}”", saved.id)
        return saved.to_dict()

    @router.post("/api/knowledge/{kb_id}/documents/{d}/approve")
    async def approve(kb_id: str, d: str):
        store = _store()
        doc = store.get_document(_doc_id(kb_id, d))
        if doc is None or doc.kb_id != kb_id:
            raise HTTPException(status_code=404, detail="No such document")
        out = store.set_document_state(doc.id, "active")
        store.log(kb_id, "approve", f"Approved “{doc.title}”", doc.id)
        return out.to_dict()

    @router.post("/api/knowledge/{kb_id}/documents/{d}/reject")
    async def reject(kb_id: str, d: str, body: RejectIn):
        store = _store()
        doc = store.get_document(_doc_id(kb_id, d))
        if doc is None or doc.kb_id != kb_id:
            raise HTTPException(status_code=404, detail="No such document")
        out = store.set_document_state(doc.id, "rejected", body.reason)
        store.log(kb_id, "reject", f"Rejected “{doc.title}”", body.reason)
        return out.to_dict()

    # ── chunks and search ────────────────────────────────────────────────

    @router.get("/api/knowledge/{kb_id}/chunks/{n}")
    async def chunk(kb_id: str, n: str, around: int = 1):
        store = _store()
        ch = store.get_chunk(f"{kb_id}#{n}")
        if ch is None:
            raise HTTPException(status_code=404, detail="No such chunk")
        doc = store.get_document(ch.document_id)
        text, _ = tools.read_text(ch.id, around, include_held=True)
        return {
            "chunk": ch.to_dict(),
            "document": doc.to_dict() if doc else None,
            "where": tools.where_from(store, doc) if doc else "",
            "as_agent_sees": text,
        }

    @router.get("/api/knowledge/{kb_id}/search")
    async def search_kb(kb_id: str, q: str = Query(..., min_length=1), limit: int = 10):
        _need_kb(kb_id)
        s = ksettings.load()
        r = await asyncio.to_thread(
            search, _store(), q, [kb_id], limit=max(1, min(20, limit)), settings=s
        )
        return r.to_dict()

    return router
