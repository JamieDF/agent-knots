"""Settings → Knowledge: chunking, hints, summaries, refresh and agent
limits. One config blob in state.db (KEY_KNOWLEDGE).

The embedding and reranker endpoints are memory's (Settings → Memory):
knowledge bases use the same models, so they're never asked for twice.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from agent_knots.storage.blobs import KEY_KNOWLEDGE, get_blob, set_blob


@dataclass
class KnowledgeHints:
    limit: int = 3
    # Like memory's cut-offs: cosine similarity without a reranker, the
    # reranker's score with one. Measured on real docs (bge-small and the
    # ms-marco MiniLM reranker, Dec 2026): relevant chunks reranked 0.3 to
    # 1.0 and unrelated ones under 0.015; similarity put relevant chunks at
    # 0.68 to 0.86 and unrelated ones as high as 0.62.
    cutoff: float = 0.65
    rerank_cutoff: float = 0.05


@dataclass
class KnowledgeSettings:
    enabled: bool = True
    # About this many tokens a chunk, overlapping the one before by
    # overlap tokens. bge-small reads 512, so 400 fits with room.
    chunk_tokens: int = 400
    overlap_tokens: int = 50
    # Files over this size are skipped.
    max_file_mb: float = 2.0
    # One model call per document for a one-line summary shown in tool
    # previews. provider "" = the memory curator's model.
    summaries: bool = True
    summary_provider: str = ""
    # Folder, repo and web sources are checked for changes this often.
    refresh_hours: float = 6.0
    # Web sources: how many pages one crawl may read at most.
    max_pages: int = 200
    hints: KnowledgeHints = field(default_factory=KnowledgeHints)
    # add_to_kb limits, per session and per note.
    max_additions: int = 5
    max_addition_tokens: int = 4000

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def from_dict(d: Any) -> KnowledgeSettings:
    s = KnowledgeSettings()
    if not isinstance(d, dict):
        return s
    for k, default in asdict(KnowledgeSettings()).items():
        if k == "hints" or k not in d:
            continue
        try:
            setattr(s, k, type(default)(d[k]))
        except TypeError, ValueError:
            pass
    h = d.get("hints")
    if isinstance(h, dict):
        for k, default in asdict(KnowledgeHints()).items():
            if k in h:
                try:
                    setattr(s.hints, k, type(default)(h[k]))
                except TypeError, ValueError:
                    pass
    s.chunk_tokens = int(_clamp(s.chunk_tokens, 100, 2000))
    s.overlap_tokens = int(_clamp(s.overlap_tokens, 0, s.chunk_tokens // 2))
    s.max_file_mb = _clamp(s.max_file_mb, 0.1, 50)
    s.refresh_hours = _clamp(s.refresh_hours, 0.25, 24 * 30)
    s.max_pages = int(_clamp(s.max_pages, 1, 5000))
    s.hints.limit = int(_clamp(s.hints.limit, 0, 10))
    s.hints.cutoff = _clamp(s.hints.cutoff, 0.0, 1.0)
    s.hints.rerank_cutoff = _clamp(s.hints.rerank_cutoff, 0.0, 1.0)
    s.max_additions = int(_clamp(s.max_additions, 0, 100))
    s.max_addition_tokens = int(_clamp(s.max_addition_tokens, 200, 20000))
    return s


def load() -> KnowledgeSettings:
    return from_dict(get_blob(KEY_KNOWLEDGE))


def save(settings: KnowledgeSettings) -> None:
    set_blob(KEY_KNOWLEDGE, settings.to_dict())
