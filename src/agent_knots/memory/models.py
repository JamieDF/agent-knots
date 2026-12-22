"""Calls to the memory model endpoints: embeddings and the reranker.

Nothing here is tied to one server. Embeddings speak TEI's ``/embed`` or
the OpenAI-style ``/v1/embeddings`` (Ollama, LM Studio, llama.cpp, vLLM);
the reranker speaks TEI's ``/rerank`` or the Cohere-style ``/v1/rerank``.
Vectors are normalised here, so cosine similarity is a plain dot product.
"""

from __future__ import annotations

import ipaddress
import math
import socket
import time
from array import array
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from agent_knots.memory.settings import Endpoint

TIMEOUT = 8.0
# Tests swap in an httpx.MockTransport; None means real network.
_transport: httpx.BaseTransport | None = None


class ModelError(RuntimeError):
    """The endpoint couldn't be reached or answered with something unusable."""


def _client() -> httpx.Client:
    return httpx.Client(timeout=TIMEOUT, transport=_transport, follow_redirects=False,
                        trust_env=False)


def _headers(ep: Endpoint) -> dict[str, str]:
    return {"Authorization": f"Bearer {ep.api_key}"} if ep.api_key else {}


def _url(base: str, path: str) -> str:
    base = base.strip().rstrip("/")
    # Accept either the server root or the full path.
    return base if base.endswith(path) else base + path


def _addresses(host: str, port: int) -> list[str]:
    return [str(info[4][0]) for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]


def endpoint_origin(url: str) -> tuple[str, str, int] | None:
    """Canonical HTTP origin, or None for a URL unsuitable for key reuse."""
    try:
        parsed = urlsplit(url.strip())
        host = parsed.hostname
        if (parsed.scheme.lower() not in ("http", "https") or not host
                or parsed.username is not None or parsed.password is not None):
            return None
        hostname = host.encode("idna").decode("ascii").lower().rstrip(".")
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    except (UnicodeError, ValueError):
        return None
    return parsed.scheme.lower(), hostname, port


def validate_endpoint_url(url: str, *, allow_private: bool = False,
                          api_key: str = "") -> None:
    """Reject malformed URLs and non-public destinations unless explicitly trusted."""
    if any(char.isspace() or ord(char) < 0x20 for char in url.strip()):
        raise ValueError("Endpoint URL must not contain whitespace or control characters.")
    try:
        parsed = urlsplit(url.strip())
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Invalid endpoint URL or port.") from exc
    if parsed.scheme.lower() not in ("http", "https") or endpoint_origin(url) is None:
        raise ValueError("Endpoint URL must be an HTTP(S) URL without embedded credentials.")
    if parsed.query or parsed.fragment:
        raise ValueError("Endpoint URL must not include a query or fragment.")
    if not parsed.hostname or "%" in parsed.hostname:
        raise ValueError("Endpoint URL has an invalid host.")
    port = port or (443 if parsed.scheme.lower() == "https" else 80)
    try:
        literal = ipaddress.ip_address(parsed.hostname)
        addresses = [literal]
    except ValueError:
        try:
            resolved = _addresses(parsed.hostname, port)
        except OSError as exc:
            raise ValueError("Endpoint host could not be resolved.") from exc
        addresses = []
        for value in resolved:
            try:
                address = ipaddress.ip_address(value.split("%", 1)[0])
            except ValueError as exc:
                raise ValueError("Endpoint host resolved to an invalid address.") from exc
            if address not in addresses:
                addresses.append(address)
    if not addresses:
        raise ValueError("Endpoint host did not resolve to an address.")
    for address in addresses:
        private_allowed = (allow_private and not address.is_link_local and not address.is_reserved
                           and not address.is_multicast and not address.is_unspecified)
        if not address.is_global and not private_allowed:
            raise ValueError("Endpoint host resolves to a private or non-public address.")
    if api_key and parsed.scheme.lower() != "https" and any(a.is_global for a in addresses):
        raise ValueError("HTTPS is required when sending an API key to a public endpoint.")


def _validate_endpoint(ep: Endpoint) -> None:
    try:
        validate_endpoint_url(ep.url, allow_private=ep.allow_private, api_key=ep.api_key)
    except ValueError as exc:
        raise ModelError(f"Invalid endpoint: {exc}") from exc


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
    _validate_endpoint(ep)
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
    _validate_endpoint(ep)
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
