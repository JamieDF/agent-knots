"""Hybrid memory search, as agents and the Memory page use it.

1. Keyword search (SQLite FTS5), top 30.
2. Meaning search: cosine similarity against every stored vector, top 30.
   A plain in-memory scan; fine for tens of thousands of memories.
3. Graph search: memories about things the query names, then one
   relation away (graph.py).
   Merge the three lists with reciprocal rank fusion.
4. Rerank the top 20 with the reranker, when one is set.
5. Weight by confidence, pinning and same-workspace scope, and keep only
   results whose relevance clears the cut-off.
6. Pick hints by maximal marginal relevance, dropping near-copies, so
   they're varied rather than five wordings of one thing.

Relevance is the reranker's score when there is one, otherwise the
cosine similarity (with a small bonus for a keyword hit), otherwise a
keyword-rank estimate. Without an embedding endpoint (or when it's down)
search falls back to keywords only.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from agent_knots.memory import models
from agent_knots.memory.settings import MemorySettings
from agent_knots.memory.settings import load as load_settings
from agent_knots.memory.store import IN_USE, Memory, MemoryStore

logger = logging.getLogger(__name__)

RRF_K = 60
CANDIDATES = 30
RERANK_TOP = 20
NEAR_COPY = 0.95
# How much a hint's own score counts against its overlap with hints already
# picked (maximal marginal relevance). 1.0 = score only.
MMR_LAMBDA = 0.8


@dataclass
class Hit:
    memory: Memory
    score: float          # what ranks it: relevance x weights, 0..1
    relevance: float      # how well it matches the query, 0..1
    keyword_rank: int | None = None
    meaning_rank: int | None = None
    similarity: float | None = None
    rerank: float | None = None
    graph_rank: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "memory": self.memory.to_dict(), "score": round(self.score, 3),
            "relevance": round(self.relevance, 3), "keyword_rank": self.keyword_rank,
            "meaning_rank": self.meaning_rank,
            "similarity": None if self.similarity is None else round(self.similarity, 3),
            "rerank": None if self.rerank is None else round(self.rerank, 3),
            "graph_rank": self.graph_rank,
        }


@dataclass
class SearchResult:
    hits: list[Hit] = field(default_factory=list)
    below_cutoff: list[Hit] = field(default_factory=list)
    mode: str = "keyword"     # "keyword", "hybrid" or "hybrid+rerank"
    cutoff: float = 0.0       # the cut-off the hits were held to
    note: str = ""            # e.g. why it fell back to keywords


def _scope_ok(scope: str, workspace: str | None) -> bool:
    """workspace None = any scope; otherwise everywhere-memories plus
    that workspace's own ("" = everywhere only)."""
    return workspace is None or scope == "" or scope == workspace


def search(
    store: MemoryStore, query: str, *, workspace: str | None = None, limit: int = 5,
    cutoff: float | None = None, states: tuple[str, ...] = IN_USE,
    exclude: set[str] | None = None, settings: MemorySettings | None = None,
    diversify: bool = True,
) -> SearchResult:
    settings = settings or load_settings()
    # Reranker scores sit on their own scale, so they get their own
    # cut-off unless the caller names one for both.
    rerank_cutoff = settings.hints.rerank_cutoff if cutoff is None else cutoff
    cutoff = settings.hints.cutoff if cutoff is None else cutoff
    exclude = exclude or set()
    query = (query or "").strip()
    result = SearchResult()
    if not query:
        return result

    # 1. keywords
    kw_ids = store.keyword_search(query, CANDIDATES * 2)
    # 2. meaning
    sims: dict[str, float] = {}
    qvec: list[float] | None = None
    ep = settings.embeddings
    if ep.configured:
        try:
            qvec = models.embed(ep, [query])[0]
            result.mode = "hybrid"
        except models.ModelError as exc:
            result.note = f"Meaning search is off: {exc}. Using keywords only."
            logger.info("memory search: %s", exc)
    vectors = store.vectors() if qvec is not None else {}
    if qvec is not None:
        for mid, (vec, scope, state) in vectors.items():
            if state in states and _scope_ok(scope, workspace) and mid not in exclude:
                sims[mid] = models.dot(qvec, vec)
    meaning_ids = sorted(sims, key=sims.__getitem__, reverse=True)[:CANDIDATES]
    # 2b. the knowledge graph: memories about things the query names
    from agent_knots.memory import graph
    try:
        graph_ids = graph.search_ids(store, query, CANDIDATES)
    except Exception as exc:  # the graph is extra; search works without it
        logger.info("memory graph search skipped: %s", exc)
        graph_ids = []

    candidates = store.get_many(list(dict.fromkeys(kw_ids + meaning_ids + graph_ids)))
    candidates = {
        mid: m for mid, m in candidates.items()
        if m.state in states and _scope_ok(m.scope, workspace) and mid not in exclude
    }
    kw_rank = {mid: i + 1 for i, mid in enumerate(i for i in kw_ids if i in candidates)}
    kw_rank = {mid: r for mid, r in kw_rank.items() if r <= CANDIDATES}
    mn_rank = {mid: i + 1 for i, mid in enumerate(i for i in meaning_ids if i in candidates)}
    gr_rank = {mid: i + 1 for i, mid in enumerate(i for i in graph_ids if i in candidates)}

    # 3. fuse
    rrf = {
        mid: (1 / (RRF_K + kw_rank[mid]) if mid in kw_rank else 0.0)
        + (1 / (RRF_K + mn_rank[mid]) if mid in mn_rank else 0.0)
        + (1 / (RRF_K + gr_rank[mid]) if mid in gr_rank else 0.0)
        for mid in candidates
    }
    rrf = {mid: v for mid, v in rrf.items() if v > 0}
    ordered = sorted(rrf, key=rrf.__getitem__, reverse=True)

    # 4. rerank
    rerank_scores: dict[str, float] = {}
    if settings.reranker.configured and ordered:
        top = ordered[:RERANK_TOP]
        try:
            scores = models.rerank(settings.reranker, query,
                                   [candidates[mid].text() for mid in top],
                                   settings.rerank_cap_tokens)
            rerank_scores = dict(zip(top, scores, strict=False))
            result.mode += "+rerank"
        except models.ModelError as exc:
            logger.info("memory rerank skipped: %s", exc)

    # 5. weigh and cut
    hits: list[Hit] = []
    for mid in ordered:
        m = candidates[mid]
        if mid in rerank_scores:
            relevance = rerank_scores[mid]
        elif rerank_scores:
            # Below the reranked top: weaker by the fused ranking, and a
            # similarity can't be compared with reranker scores. Listed
            # in search, never a hint.
            relevance = 0.0
        elif mid in sims:
            relevance = min(1.0, sims[mid] + (0.05 if mid in kw_rank else 0.0))
        elif mid in kw_rank:
            relevance = max(0.5, 0.9 - 0.05 * (kw_rank[mid] - 1))
        elif mid in gr_rank:
            relevance = max(0.5, 0.85 - 0.05 * (gr_rank[mid] - 1))
        else:
            continue
        weight = 0.7 + 0.3 * m.confidence
        if m.pinned:
            weight *= 1.15
        if workspace and m.scope == workspace:
            weight *= 1.05
        hits.append(Hit(memory=m, score=min(1.0, relevance * weight), relevance=relevance,
                        keyword_rank=kw_rank.get(mid), meaning_rank=mn_rank.get(mid),
                        similarity=sims.get(mid), rerank=rerank_scores.get(mid),
                        graph_rank=gr_rank.get(mid)))
    hits.sort(key=lambda h: h.score, reverse=True)

    result.cutoff = rerank_cutoff if rerank_scores else cutoff
    above = []
    for h in hits:
        (above if h.relevance >= result.cutoff else result.below_cutoff).append(h)
    if not (diversify and qvec is not None):
        result.hits = above[:limit]
        return result

    # 6. vary: maximal marginal relevance. Each next hint is the best
    # balance of its own score and how different it is from those already
    # picked, so five hints aren't five wordings of one thing. Near-copies
    # are dropped outright.
    def vec(h: Hit):
        return vectors[h.memory.id][0] if h.memory.id in vectors else None

    kept: list[Hit] = []
    pool = list(above)
    while pool and len(kept) < limit:
        best, best_val = None, -1e9
        for h in pool:
            v = vec(h)
            overlap = max((models.dot(v, kv) for k in kept if (kv := vec(k)) is not None),
                          default=0.0) if v is not None else 0.0
            val = MMR_LAMBDA * h.score - (1 - MMR_LAMBDA) * overlap
            if val > best_val:
                best, best_val = h, val
        assert best is not None
        pool.remove(best)
        v = vec(best)
        if v is not None and any((kv := vec(k)) is not None and models.dot(v, kv) >= NEAR_COPY
                                 for k in kept):
            continue
        kept.append(best)
    result.hits = kept
    return result


def embed_missing(store: MemoryStore, settings: MemorySettings | None = None,
                  batch: int = 32, limit: int = 500) -> int:
    """Fill in vectors for memories saved while the endpoint was down, or
    after the embedding model changed. Returns how many were embedded."""
    settings = settings or load_settings()
    ep = settings.embeddings
    if not ep.configured:
        return 0
    model = ep.model or ep.url
    done = 0
    while done < limit:
        todo = store.missing_embeddings(model, batch)
        if not todo:
            break
        vecs = models.embed(ep, [m.text() for m in todo])
        for m, vec in zip(todo, vecs, strict=False):
            store.set_embedding(m.id, vec, model)
        done += len(todo)
    return done


def embedding_for(text: str, settings: MemorySettings | None = None) -> tuple[list[float] | None, str]:
    """A vector for text and the model name to store with it, or (None, "")
    when there's no endpoint or it's down (filled in later)."""
    settings = settings or load_settings()
    ep = settings.embeddings
    if not ep.configured:
        return None, ""
    # One retry: a memory saved without a vector is invisible to meaning
    # search and to the judge until the next tidy fills it in, and a box
    # that is also serving the chat model can be slow to answer once.
    for attempt in (1, 2):
        try:
            return models.embed(ep, [text])[0], ep.model or ep.url
        except models.ModelError as exc:
            if attempt == 2:
                logger.info("memory embed deferred: %s", exc)
    return None, ""
