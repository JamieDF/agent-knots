"""Calls to the memory model endpoints: embeddings and the reranker.

Nothing here is tied to one server. Embeddings speak TEI's ``/embed`` or
the OpenAI-style ``/v1/embeddings`` (Ollama, LM Studio, llama.cpp, vLLM);
the reranker speaks TEI's ``/rerank`` or the Cohere-style ``/v1/rerank``.
Vectors are normalised here, so cosine similarity is a plain dot product.
"""

from __future__ import annotations

import math
import time
from array import array
from dataclasses import dataclass

import httpx

from agent_knots.memory.settings import Endpoint

TIMEOUT = 8.0
# Tests swap in an httpx.MockTransport; None means real network.
_transport: httpx.BaseTransport | None = None


class ModelError(RuntimeError):
    """The endpoint couldn't be reached or answered with something unusable."""


def _client() -> httpx.Client:
    return httpx.Client(timeout=TIMEOUT, transport=_transport)


def _headers(ep: Endpoint) -> dict[str, str]:
    return {"Authorization": f"Bearer {ep.api_key}"} if ep.api_key else {}


def _url(base: str, path: str) -> str:
    base = base.rstrip("/")
    # Accept either the server root or the full path.
    return base if base.endswith(path) else base + path


def normalise(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def to_blob(vec: list[float]) -> bytes:
    return array("f", vec).tobytes()


def from_blob(blob: bytes | None) -> array | None:
    if not blob:
        return None
    a = array("f")
    a.frombytes(blob)
    return a


def dot(a: list[float] | array, b: list[float] | array) -> float:
    return sum(x * y for x, y in zip(a, b, strict=False))


def embed(ep: Endpoint, texts: list[str]) -> list[list[float]]:
    """One normalised vector per text."""
    if not ep.configured:
        raise ModelError("No embedding endpoint is set")
    if not texts:
        return []
    try:
        with _client() as c:
            if ep.api == "openai":
                body: dict = {"input": texts}
                if ep.model:
                    body["model"] = ep.model
                r = c.post(_url(ep.url, "/v1/embeddings"), json=body, headers=_headers(ep))
                r.raise_for_status()
                rows = sorted(r.json()["data"], key=lambda d: d.get("index", 0))
                vecs = [row["embedding"] for row in rows]
            else:
                r = c.post(_url(ep.url, "/embed"), json={"inputs": texts, "truncate": True},
                           headers=_headers(ep))
                r.raise_for_status()
                vecs = r.json()
    except (httpx.HTTPError, OSError, KeyError, TypeError, ValueError) as exc:
        raise ModelError(f"Embedding request failed: {exc}") from exc
    if not isinstance(vecs, list) or len(vecs) != len(texts):
        raise ModelError("Embedding endpoint returned the wrong number of vectors")
    return [normalise([float(v) for v in vec]) for vec in vecs]


def cap_text(text: str, tokens: int) -> str:
    """Roughly `tokens` tokens of text (about 4 characters a token), cut at
    a word boundary. Keeps reranker candidates inside its window."""
    limit = max(16, tokens) * 4
    if len(text) <= limit:
        return text
    cut = text[:limit]
    return cut[: cut.rfind(" ")] if " " in cut else cut


def rerank(ep: Endpoint, query: str, texts: list[str], cap_tokens: int = 240) -> list[float]:
    """A relevance score for each text, in the order given. TEI's scores
    are already 0..1 for cross-encoders; Cohere-style relevance_score too."""
    if not ep.configured:
        raise ModelError("No reranker endpoint is set")
    if not texts:
        return []
    capped = [cap_text(t, cap_tokens) for t in texts]
    try:
        with _client() as c:
            if ep.api == "cohere":
                body: dict = {"query": query, "documents": capped}
                if ep.model:
                    body["model"] = ep.model
                r = c.post(_url(ep.url, "/v1/rerank"), json=body, headers=_headers(ep))
                r.raise_for_status()
                rows = r.json()["results"]
                scores = {int(row["index"]): float(row["relevance_score"]) for row in rows}
            else:
                r = c.post(_url(ep.url, "/rerank"),
                           json={"query": query, "texts": capped, "truncate": True},
                           headers=_headers(ep))
                r.raise_for_status()
                scores = {int(row["index"]): float(row["score"]) for row in r.json()}
    except (httpx.HTTPError, OSError, KeyError, TypeError, ValueError) as exc:
        raise ModelError(f"Rerank request failed: {exc}") from exc
    return [_squash(scores.get(i, 0.0)) for i in range(len(texts))]


def _squash(score: float) -> float:
    """TEI returns raw logits for some cross-encoders; map anything
    outside 0..1 through a sigmoid so the cut-off means the same thing."""
    if 0.0 <= score <= 1.0:
        return score
    return 1.0 / (1.0 + math.exp(-score))


@dataclass
class ProbeResult:
    ok: bool
    ms: int
    detail: str


def probe(kind: str, ep: Endpoint) -> ProbeResult:
    """Send one small request and time it, for Settings' Test button."""
    start = time.monotonic()
    try:
        if kind == "embeddings":
            vec = embed(ep, ["agent-knots memory test"])[0]
            detail = f"{len(vec)} dimensions"
        else:
            scores = rerank(ep, "what is this?", ["a memory test", "something else"])
            detail = f"scores {', '.join(f'{s:.2f}' for s in scores)}"
    except ModelError as exc:
        return ProbeResult(False, int((time.monotonic() - start) * 1000), str(exc))
    return ProbeResult(True, int((time.monotonic() - start) * 1000), detail)
