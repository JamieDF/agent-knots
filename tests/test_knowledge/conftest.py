"""Knowledge tests reuse memory's fake embedding, rerank and chat servers."""

from __future__ import annotations

import json

import httpx
import pytest

from tests.test_memory.conftest import (  # noqa: F401
    FakeChat,
    FakeModels,
    client,
    fake_chat,
    fake_models,
    fake_vec,
    home,
    mgr,
    with_embeddings,
)


@pytest.fixture(autouse=True)
def _summaries(fake_chat):  # noqa: F811
    """Answer summary requests with the document's title line."""
    original = fake_chat.handler

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        if "summarise a document" in body["messages"][0]["content"]:
            fake_chat.requests.append(body)
            first = body["messages"][1]["content"].splitlines()[0].removeprefix("Title: ")
            reply = {"summary": f"About {first}."}
            return httpx.Response(
                200, json={"choices": [{"message": {"content": json.dumps(reply)}}]}
            )
        return original(request)

    from agent_knots.memory import llm

    llm._transport = httpx.MockTransport(handler)
    yield fake_chat


@pytest.fixture
def docs(tmp_path):
    """A small folder of notes. Also lowers the hint cut-off: the fake
    bag-of-words vectors score lower than real models do."""
    from agent_knots.knowledge import settings as ksettings

    s = ksettings.load()
    s.hints.cutoff = 0.2
    ksettings.save(s)
    root = tmp_path / "notes"
    (root / "runbooks").mkdir(parents=True)
    (root / "node_modules").mkdir()
    (root / "runbooks" / "deploy.md").write_text(
        "# Deploying shop-api\n\n## Rolling back a release\n\n"
        "Run `make rollback VERSION=x` from the release host. Rollbacks take about four minutes "
        "and the health check must pass before traffic returns.\n\n"
        "## Database migrations\n\nMigrations run before the new containers start. A failed "
        "migration stops the deploy and pages the on-call.\n"
    )
    (root / "webhooks.md").write_text(
        "# Stripe webhooks\n\n## Verifying signatures\n\nAlways verify the signature with the raw "
        "request body, never the parsed JSON, or verification fails.\n"
    )
    (root / "notes.txt").write_text("Coffee machine is on the third floor.")
    (root / "node_modules" / "junk.md").write_text("# Junk\n\nshould be ignored")
    (root / "image.png").write_bytes(b"\x89PNG\r\n")
    return root
