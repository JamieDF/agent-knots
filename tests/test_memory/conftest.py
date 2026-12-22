"""A fake embedding and rerank server, so memory tests need no models.

Vectors are bags of hashed words: texts sharing words point the same way,
which is all hybrid search and duplicate detection need to be tested."""

from __future__ import annotations

import hashlib
import json
import math
import re
import tempfile
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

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
    monkeypatch.setattr(models, "_addresses", lambda host, port: ["8.8.8.8"])
    return fm


@pytest.fixture
def with_embeddings(fake_models):
    s = msettings.load()
    s.embeddings = msettings.Endpoint(api="tei", url="http://models.test:8090", model="fake-bge")
    s.hints.cutoff = 0.3
    msettings.save(s)
    return fake_models


class FakeChat:
    """A fake OpenAI-style chat model for the curator. Replies are queued
    per job (told apart by the system prompt); with none queued it finds
    nothing and judges everything new."""

    def __init__(self) -> None:
        self.extract: list[dict] = []
        self.judge: list[dict] = []
        self.summary: list[dict] = []
        self.merge: list[dict] = []
        self.review: list[dict] = []
        self.requests: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        self.requests.append(body)
        system = body["messages"][0]["content"]
        if "compare a new memory" in system:
            reply = self.judge.pop(0) if self.judge else {"case": "new"}
        elif "merge near-duplicate" in system:
            reply = self.merge.pop(0) if self.merge else {"hint": ""}
        elif "review a prompt" in system:
            reply = self.review.pop(0) if self.review else {"new_text": ""}
        elif "task was just approved" in system:
            reply = self.summary.pop(0) if self.summary else {"hint": ""}
        elif "memory curator" in system:
            reply = self.extract.pop(0) if self.extract else {"memories": []}
        else:
            reply = {"ok": True}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(reply)}}]})


@pytest.fixture(autouse=True)
def fake_chat(monkeypatch):
    from agent_knots.memory import llm

    fc = FakeChat()
    monkeypatch.setattr(llm, "_transport", httpx.MockTransport(fc.handler))
    return fc


# ── a session manager and an API client ─────────────────────────────────

from agent_knots.storage import reset_stores  # noqa: E402


@pytest.fixture
def home(tmp_path, monkeypatch):
    from agent_knots.session.runtime import set_runtime_type

    monkeypatch.setenv("AGENT_KNOTS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_KNOTS_API_KEY", "sk-fake")
    monkeypatch.setenv("AGENT_KNOTS_MODEL", "fake/model")
    monkeypatch.setenv("AGENT_KNOTS_BASE_URL", "http://fake-does-not-exist.invalid")
    reset_stores()
    set_runtime_type("inprocess")
    yield tmp_path / "home"
    reset_stores()


@pytest.fixture
def mgr():
    from agent_knots.session.manager import SessionManager

    with tempfile.TemporaryDirectory() as d:
        yield SessionManager(Path(d))


@pytest.fixture
async def client(home, mgr):
    from agent_knots.cockpit.web.auth import load_or_create_token
    from agent_knots.cockpit.web.server import create_app
    from agent_knots.config import cockpit_token_file

    token = load_or_create_token(cockpit_token_file())
    app = create_app(mgr)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        c.cookies.set("agent-knots-session", token)
        yield c
