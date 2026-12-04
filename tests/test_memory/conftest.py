"""A fake embedding and rerank server, so memory tests need no models.

Vectors are bags of hashed words: texts sharing words point the same way,
which is all hybrid search and duplicate detection need to be tested."""

from __future__ import annotations

import hashlib
import json
import math
import re

import httpx
import pytest

from agent_knots.memory import models
from agent_knots.memory import settings as msettings

DIMS = 64


def fake_vec(text: str) -> list[float]:
    v = [0.0] * DIMS
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        h = int(hashlib.md5(w.encode()).hexdigest(), 16)
        v[h % DIMS] += 1.0 if (h >> 8) % 2 else -1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def _overlap(q: str, t: str) -> float:
    a, b = set(re.findall(r"[a-z0-9]+", q.lower())), set(re.findall(r"[a-z0-9]+", t.lower()))
    return len(a & b) / max(1, len(a))


class FakeModels:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.down = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append(path)
        if self.down:
            raise httpx.ConnectError("down", request=request)
        body = json.loads(request.content or b"{}")
        if path.endswith("/embed"):
            return httpx.Response(200, json=[fake_vec(t) for t in body["inputs"]])
        if path.endswith("/v1/embeddings"):
            data = [{"index": i, "embedding": fake_vec(t)} for i, t in enumerate(body["input"])]
            return httpx.Response(200, json={"data": data})
        if path.endswith("/v1/rerank"):
            res = [{"index": i, "relevance_score": _overlap(body["query"], d)}
                   for i, d in enumerate(body["documents"])]
            return httpx.Response(200, json={"results": res})
        if path.endswith("/rerank"):
            return httpx.Response(200, json=[{"index": i, "score": _overlap(body["query"], t)}
                                             for i, t in enumerate(body["texts"])])
        return httpx.Response(404)


@pytest.fixture
def fake_models(monkeypatch):
    fm = FakeModels()
    monkeypatch.setattr(models, "_transport", httpx.MockTransport(fm.handler))
    return fm


@pytest.fixture
def with_embeddings(fake_models):
    s = msettings.load()
    s.embeddings = msettings.Endpoint(api="tei", url="http://models.test:8090", model="fake-bge")
    s.hints.cutoff = 0.3
    msettings.save(s)
    return fake_models
