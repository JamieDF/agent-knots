"""Indexing: read a knowledge base's sources, split documents into chunks,
embed them, then give each document a one-line summary.

One job runs at a time, in a background thread, so a big docs set never
competes with itself for the embedding box. Unchanged documents (same
version marker, or same content hash) are skipped, and documents gone from
their source are removed. Search works as soon as chunks are written;
summaries follow.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Any

from agent_knots.knowledge import extract
from agent_knots.knowledge.settings import KnowledgeSettings
from agent_knots.knowledge.settings import load as load_settings
from agent_knots.knowledge.sources import SourceError, list_items
from agent_knots.knowledge.store import ChunkIn, Document, KnowledgeStore, Source
from agent_knots.memory import models
from agent_knots.memory.settings import load as load_memory_settings

logger = logging.getLogger(__name__)

EMBED_BATCH = 32
LOOP_SECONDS = 60
SUMMARY_TOKENS = 1500


def _store() -> KnowledgeStore:
    from agent_knots.storage import knowledge_store

    return knowledge_store()


@dataclass
class Progress:
    kb_id: str = ""
    phase: str = ""  # "reading", "summaries", "" when idle
    done: int = 0
    total: int = 0
    current: str = ""
    started_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Jobs:
    running: Progress | None = None
    queued: list[str] = field(default_factory=list)


_lock = threading.Lock()
jobs = Jobs()
_worker: threading.Thread | None = None


def status(kb_id: str) -> dict[str, Any]:
    with _lock:
        if jobs.running is not None and jobs.running.kb_id == kb_id:
            return {"state": "indexing", **jobs.running.to_dict()}
        if kb_id in jobs.queued:
            return {"state": "queued"}
    return {"state": "idle"}


def queue(kb_id: str) -> None:
    """Index a knowledge base soon (no-op if it's already waiting)."""
    global _worker
    with _lock:
        if kb_id in jobs.queued:
            return
        jobs.queued.append(kb_id)
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_drain, name="knowledge-indexer", daemon=True)
            _worker.start()


def _drain() -> None:
    while True:
        with _lock:
            if not jobs.queued:
                jobs.running = None
                return
            kb_id = jobs.queued.pop(0)
            jobs.running = Progress(kb_id=kb_id, phase="reading", started_at=time.time())
        try:
            index_kb(kb_id)
        except Exception:
            logger.exception("knowledge: indexing %s failed", kb_id)
        finally:
            with _lock:
                jobs.running = None


def wait_idle(timeout: float = 30.0) -> bool:
    """Block until no job is running or queued (tests, scripts)."""
    end = time.time() + timeout
    while time.time() < end:
        with _lock:
            if (
                jobs.running is None
                and not jobs.queued
                and (_worker is None or not _worker.is_alive())
            ):
                return True
        time.sleep(0.02)
    return False


def _progress(**kw: Any) -> None:
    with _lock:
        if jobs.running is not None:
            for k, v in kw.items():
                setattr(jobs.running, k, v)


# ── indexing ───────────────────────────────────────────────────────────


def make_chunks(
    title: str, doc: extract.Extracted, settings: KnowledgeSettings, embed: bool = True
) -> list[ChunkIn]:
    """Chunk a document and embed the chunks when an endpoint is set. A
    failed embed leaves vectors empty; the refresh loop fills them in."""
    pieces = extract.chunk(doc, settings.chunk_tokens, settings.overlap_tokens)
    out = [
        ChunkIn(
            heading=extract.SEP.join(p for p in (title, pc.heading) if p),
            text=pc.text,
            tokens=pc.tokens,
        )
        for pc in pieces
    ]
    ep = load_memory_settings().embeddings
    if not (embed and ep.configured and out):
        return out
    model = ep.model or ep.url
    texts = [extract.embed_text(title, pc) for pc in pieces]
    try:
        for i in range(0, len(texts), EMBED_BATCH):
            vecs = models.embed(ep, texts[i : i + EMBED_BATCH])
            for ch, v in zip(out[i : i + EMBED_BATCH], vecs, strict=False):
                ch.vector, ch.model = v, model
    except models.ModelError as exc:
        logger.info("knowledge: embedding deferred: %s", exc)
        for ch in out:
            ch.vector, ch.model = None, ""
    return out


def index_source(store: KnowledgeStore, src: Source, settings: KnowledgeSettings) -> dict[str, int]:
    """Bring one source's documents up to date. Returns counts."""
    counts = {"added": 0, "updated": 0, "unchanged": 0, "removed": 0, "skipped": 0}
    if src.kind == "agent":
        return counts
    max_bytes = int(settings.max_file_mb * 1024 * 1024)
    try:
        items, state = list_items(src, max_bytes, settings.max_pages)
    except (SourceError, OSError) as exc:
        store.set_source_state(src.id, None, error=str(exc))
        raise SourceError(str(exc)) from exc
    existing = {d.path: d for d in store.documents_for_source(src.id)}
    _progress(total=len(items), done=0)
    for n, item in enumerate(items, 1):
        _progress(done=n - 1, current=item.path)
        old = existing.pop(item.path, None)
        if old is not None and old.version and old.version == item.version:
            counts["unchanged"] += 1
            continue
        try:
            data, ctype = item.read()
        except SourceError, OSError:
            counts["skipped"] += 1
            if old is not None:
                counts["unchanged"] += 1
                counts["skipped"] -= 1
            continue
        digest = hashlib.sha256(data).hexdigest()
        if old is not None and old.content_hash == digest:
            store.touch_document(old.id, item.version, item.modified)
            counts["unchanged"] += 1
            continue
        doc = extract.extract(item.path, data, ctype)
        if doc is None or not doc.sections:
            counts["skipped"] += 1
            if old is not None:
                store.delete_document(old.id)
            continue
        chunks = make_chunks(doc.title, doc, settings)
        store.save_document(
            src.kb_id,
            src.id,
            item.path,
            title=doc.title,
            content_hash=digest,
            version=item.version,
            chunks=chunks,
            modified_at=item.modified,
            doc_id=old.id if old else "",
        )
        counts["updated" if old else "added"] += 1
    for gone in existing.values():
        store.delete_document(gone.id)
        counts["removed"] += 1
    store.set_source_state(src.id, state if state else src.state, error="")
    return counts


def index_kb(kb_id: str, settings: KnowledgeSettings | None = None) -> dict[str, int]:
    """Index every source of a knowledge base, then summarise new documents."""
    store = _store()
    settings = settings or load_settings()
    kb = store.get_kb(kb_id)
    if kb is None:
        return {}
    total = {"added": 0, "updated": 0, "unchanged": 0, "removed": 0, "skipped": 0}
    errors: list[str] = []
    started = time.time()
    for src in store.sources(kb_id):
        _progress(phase="reading", current=src.location)
        try:
            counts = index_source(store, src, settings)
        except SourceError as exc:
            errors.append(f"{src.location}: {exc}")
            continue
        for k, v in counts.items():
            total[k] += v
    store.update_kb(kb_id, indexed_at=time.time())
    changed = total["added"] + total["updated"] + total["removed"]
    if changed or errors:
        parts = [f"{total[k]} {k}" for k in ("added", "updated", "removed", "skipped") if total[k]]
        title = ("Indexed: " + ", ".join(parts)) if parts else "Checked sources"
        store.log(
            kb_id,
            "index",
            title,
            "\n".join(errors) + (f"\nTook {time.time() - started:.0f}s" if changed else ""),
        )
    embed_missing(store, kb_id=kb_id)
    if settings.summaries:
        _progress(phase="summaries", done=0, total=store.counts(kb_id)["unsummarised"])
        _done, problem = summarise_missing(store, settings, kb_id=kb_id)
        if problem:
            store.log(kb_id, "summaries", "Summaries are waiting: the model didn't answer", problem)
    return total


def embed_missing(store: KnowledgeStore, *, kb_id: str = "", limit: int = 2000) -> int:
    """Embed chunks saved while the endpoint was down, or after the
    embedding model changed."""
    ep = load_memory_settings().embeddings
    if not ep.configured:
        return 0
    model = ep.model or ep.url
    done = 0
    while done < limit:
        todo = store.missing_embeddings(model, EMBED_BATCH)
        if kb_id:
            todo = [c for c in todo if c.kb_id == kb_id] or todo
        if not todo:
            break
        docs = store.get_documents(list({c.document_id for c in todo}))
        texts = []
        for c in todo:
            d = docs.get(c.document_id)
            title = d.title if d else ""
            heading = (
                c.heading
                if c.heading.startswith(title)
                else extract.SEP.join(p for p in (title, c.heading) if p)
            )
            texts.append(f"{heading}\n{c.text}" if heading else c.text)
        try:
            vecs = models.embed(ep, texts)
        except models.ModelError as exc:
            logger.info("knowledge: embedding deferred: %s", exc)
            break
        store.set_embeddings([(c.id, v) for c, v in zip(todo, vecs, strict=False)], model)
        done += len(todo)
    return done


# ── summaries ──────────────────────────────────────────────────────────

SUMMARY_SYSTEM = (
    "You summarise a document for a coding agent's search results. Reply with JSON "
    '{"summary": "..."}: one plain sentence, at most 25 words, saying what the document '
    "covers and when it would help. No preamble, no markdown."
)


def document_text(store: KnowledgeStore, doc: Document, max_tokens: int = SUMMARY_TOKENS) -> str:
    """The document's title, its headings and its start, for summarising."""
    chunks = store.chunks_of(doc.id)
    heads = list(dict.fromkeys(c.heading for c in chunks if c.heading))
    body, used = [], 0
    for c in chunks:
        if used + c.tokens > max_tokens:
            break
        body.append(c.text)
        used += c.tokens
    return (
        f"Title: {doc.title}\nPath: {doc.path}\nSections: "
        + "; ".join(heads[:40])
        + "\n\n"
        + "\n\n".join(body)
    )


def summarise(store: KnowledgeStore, doc: Document, settings: KnowledgeSettings) -> str:
    from agent_knots.memory import llm

    msettings = load_memory_settings()
    provider = llm.provider_for(settings.summary_provider or msettings.curator.provider)
    if provider is None:
        raise models.ModelError("No model is set up for summaries")
    out = llm.chat_json(provider, SUMMARY_SYSTEM, document_text(store, doc), max_tokens=120)
    # An empty reply still marks it done (with the title), so a document
    # the model won't summarise isn't asked about forever.
    summary = " ".join(str(out.get("summary") or "").split()) or doc.title or doc.path
    store.set_summary(doc.id, summary)
    return summary


def summarise_missing(
    store: KnowledgeStore, settings: KnowledgeSettings, *, kb_id: str = "", limit: int = 500
) -> tuple[int, str]:
    """Summarise documents that have none. Returns how many, and why it
    stopped early (the model's error) or ""."""
    from agent_knots.memory.models import ModelError

    done = 0
    while done < limit:
        todo = store.missing_summaries(50)
        if kb_id:
            todo = [d for d in todo if d.kb_id == kb_id]
        if not todo:
            break
        progressed = False
        for d in todo:
            _progress(current=d.path)
            try:
                if summarise(store, d, settings):
                    progressed = True
            except ModelError as exc:
                logger.info("knowledge: summary skipped: %s", exc)
                return done, str(exc)
            done += 1
            _progress(done=done)
        if not progressed:
            break
    return done, ""


# ── the refresh loop ───────────────────────────────────────────────────


def due_kbs(
    store: KnowledgeStore, settings: KnowledgeSettings, now: float | None = None
) -> list[str]:
    """Knowledge bases with a folder, repo or web source not checked for
    refresh_hours."""
    now = now or time.time()
    out: list[str] = []
    enabled = {kb.id for kb in store.list_kbs() if kb.enabled}
    for src in store.sources():
        if src.kb_id not in enabled or src.kind not in ("folder", "repo_path", "url"):
            continue
        if src.checked_at is None or now - src.checked_at >= settings.refresh_hours * 3600:
            if src.kb_id not in out:
                out.append(src.kb_id)
    return out


RETRY_SECONDS = 30 * 60
_retried: dict[str, float] = {}


def unfinished_kbs(store: KnowledgeStore, now: float | None = None) -> list[str]:
    """Knowledge bases with chunks not embedded or documents not
    summarised (a model was down), retried at most every 30 minutes."""
    now = now or time.time()
    out = []
    for kb in store.list_kbs():
        if not kb.enabled or now - _retried.get(kb.id, 0) < RETRY_SECONDS:
            continue
        c = store.counts(kb.id)
        if c["unembedded"] or c["unsummarised"]:
            _retried[kb.id] = now
            out.append(kb.id)
    return out


async def refresh_loop() -> None:
    """Started by the server: once a minute, queue knowledge bases whose
    sources are due a check, or whose embeddings or summaries are
    unfinished."""
    while True:
        try:
            settings = load_settings()
            if settings.enabled:
                store = _store()
                for kb_id in dict.fromkeys(due_kbs(store, settings) + unfinished_kbs(store)):
                    queue(kb_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("knowledge refresh check failed")
        await asyncio.sleep(LOOP_SECONDS)
