"""Search over knowledge base chunks, the same way memory search works:
keywords (FTS5) and meaning (cosine over stored vectors), fused by
reciprocal rank, reranked when a reranker is set, then cut off by
relevance. At most two chunks of one document are kept, so one long page
can't fill every slot.

Which knowledge bases a session searches comes from attachments
(scope.py); search itself takes a list of ids.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from agent_knots.knowledge.settings import KnowledgeSettings
from agent_knots.knowledge.settings import load as load_settings
from agent_knots.knowledge.store import Chunk, Document, KnowledgeStore
from agent_knots.memory import models
from agent_knots.memory.settings import load as load_memory_settings

logger = logging.getLogger(__name__)

RRF_K = 60
CANDIDATES = 40
RERANK_TOP = 20
PER_DOC = 2
NEAR_COPY = 0.97


@dataclass
class KbHit:
    chunk: Chunk
    document: Document
    kb_name: str
    relevance: float
    keyword_rank: int | None = None
    meaning_rank: int | None = None
    similarity: float | None = None
    rerank: float | None = None

    @property
    def ref(self) -> str:
        return f"kb:{self.chunk.id}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "chunk": self.chunk.to_dict(),
            "document": self.document.to_dict(),
            "kb_name": self.kb_name,
            "ref": self.ref,
            "relevance": round(self.relevance, 3),
            "keyword_rank": self.keyword_rank,
            "meaning_rank": self.meaning_rank,
            "similarity": None if self.similarity is None else round(self.similarity, 3),
            "rerank": None if self.rerank is None else round(self.rerank, 3),
        }


@dataclass
class KbResult:
    hits: list[KbHit] = field(default_factory=list)
    below_cutoff: list[KbHit] = field(default_factory=list)
    mode: str = "keyword"
    cutoff: float = 0.0
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "hits": [h.to_dict() for h in self.hits],
            "below_cutoff": [h.to_dict() for h in self.below_cutoff],
            "mode": self.mode,
            "cutoff": self.cutoff,
            "note": self.note,
        }


def search(
    store: KnowledgeStore,
    query: str,
    kb_ids: list[str],
    *,
    limit: int = 5,
    exclude: set[str] | None = None,
    settings: KnowledgeSettings | None = None,
    cutoff: float | None = None,
) -> KbResult:
    settings = settings or load_settings()
    msettings = load_memory_settings()
    exclude = exclude or set()
    result = KbResult()
    kbs = {kb.id: kb for kb in store.list_kbs() if kb.id in kb_ids and kb.enabled}
    ids = list(kbs)
    if not query.strip() or not ids:
        return result

    # 1. keywords
    kw_ids = [c for c in store.keyword_search(query, ids, CANDIDATES) if c not in exclude]

    # 2. meaning
    sims: dict[str, float] = {}
    vectors: dict[str, Any] = {}
    ep = msettings.embeddings
    if ep.configured:
        try:
            qvec = models.embed(ep, [query])[0]
            result.mode = "hybrid"
            for kb_id in ids:
                for cid, (vec, _doc) in store.vectors(kb_id).items():
                    if cid in exclude:
                        continue
                    vectors[cid] = vec
                    sims[cid] = models.dot(qvec, vec)
        except models.ModelError as exc:
            result.note = f"Meaning search is off: {exc}. Using keywords only."
    meaning_ids = sorted(sims, key=sims.__getitem__, reverse=True)[:CANDIDATES]

    # 3. fuse
    kw_rank = {cid: i + 1 for i, cid in enumerate(kw_ids)}
    mn_rank = {cid: i + 1 for i, cid in enumerate(meaning_ids)}
    rrf = {
        cid: (1 / (RRF_K + kw_rank[cid]) if cid in kw_rank else 0.0)
        + (1 / (RRF_K + mn_rank[cid]) if cid in mn_rank else 0.0)
        for cid in dict.fromkeys(kw_ids + meaning_ids)
    }
    ordered = sorted(rrf, key=rrf.__getitem__, reverse=True)
    chunks = store.get_chunks(ordered)
    docs = store.get_documents(list({c.document_id for c in chunks.values()}))
    ordered = [
        cid
        for cid in ordered
        if cid in chunks
        and (d := docs.get(chunks[cid].document_id)) is not None
        and d.state == "active"
    ]

    def text(cid: str) -> str:
        c = chunks[cid]
        return f"{c.heading}\n{c.text}" if c.heading else c.text

    # 4. rerank
    rr: dict[str, float] = {}
    if msettings.reranker.configured and ordered:
        top = ordered[:RERANK_TOP]
        try:
            scores = models.rerank(
                msettings.reranker, query, [text(c) for c in top], msettings.rerank_cap_tokens
            )
            rr = dict(zip(top, scores, strict=False))
            result.mode += "+rerank"
            ordered = sorted(top, key=rr.__getitem__, reverse=True) + ordered[RERANK_TOP:]
        except models.ModelError as exc:
            logger.info("knowledge rerank skipped: %s", exc)

    # 5. relevance and cut-off
    hits: list[KbHit] = []
    for cid in ordered:
        c = chunks[cid]
        if cid in rr:
            rel = rr[cid]
        elif rr:
            rel = 0.0
        elif cid in sims:
            rel = min(1.0, sims[cid] + (0.05 if cid in kw_rank else 0.0))
        else:
            rel = max(0.5, 0.9 - 0.05 * (kw_rank[cid] - 1))
        hits.append(
            KbHit(
                chunk=c,
                document=docs[c.document_id],
                kb_name=kbs[c.kb_id].name,
                relevance=rel,
                keyword_rank=kw_rank.get(cid),
                meaning_rank=mn_rank.get(cid),
                similarity=sims.get(cid),
                rerank=rr.get(cid),
            )
        )
    hits.sort(key=lambda h: h.relevance, reverse=True)
    # With a reranker, a chunk passes on either score. The cross-encoder
    # is sharp on short questions but scores a long, many-part request
    # (a task, a chat message with two asks) near zero even for the doc
    # it is about, while plain similarity still ranks that doc well.
    either = cutoff is None and bool(rr)
    if cutoff is None:
        cutoff = settings.hints.rerank_cutoff if rr else settings.hints.cutoff
    result.cutoff = cutoff

    def passes(h: KbHit) -> bool:
        if h.relevance >= cutoff:
            return True
        return either and h.similarity is not None and h.similarity >= settings.hints.cutoff

    # 6. at most PER_DOC chunks a document, no near-copies
    per_doc: dict[str, int] = {}
    for h in hits:
        if not passes(h):
            result.below_cutoff.append(h)
            continue
        if len(result.hits) >= limit:
            continue
        if per_doc.get(h.document.id, 0) >= PER_DOC:
            continue
        v = vectors.get(h.chunk.id)
        if v is not None and any(
            (kv := vectors.get(k.chunk.id)) is not None and models.dot(v, kv) >= NEAR_COPY
            for k in result.hits
        ):
            continue
        per_doc[h.document.id] = per_doc.get(h.document.id, 0) + 1
        result.hits.append(h)
    return result
