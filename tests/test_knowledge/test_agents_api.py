"""Attachments, hints in sessions, the knowledge tools, agent notes and
approval, and the /api/knowledge routes."""

from __future__ import annotations

import pytest

from agent_knots.knowledge import hints, ingest
from agent_knots.knowledge import settings as ksettings
from agent_knots.knowledge.store import Attachment
from agent_knots.knowledge.tools import make_knowledge_tools
from agent_knots.prompts import PromptContext, build_layers
from agent_knots.storage import knowledge_store


def _indexed(docs, attach: list[Attachment] | None = None, additions: str = "hold"):
    st = knowledge_store()
    kb = st.create_kb("Team notes", "Runbooks and notes", additions)
    st.add_source(kb.id, "folder", str(docs))
    st.set_attachments(
        kb.id, attach if attach is not None else [Attachment(kb_id=kb.id, target="everywhere")]
    )
    ingest.index_kb(kb.id)
    return st, kb


class TestScope:
    def test_unattached_is_never_seen(self, home, with_embeddings, docs):
        st, kb = _indexed(docs, attach=[])
        assert hints.visible("shop", "builder") == {}
        assert hints.prepare_start("s0", "roll back a release", "shop", "builder") == []

    def test_workspace_role_and_modes(self, home, with_embeddings, docs):
        st, kb = _indexed(
            docs,
            attach=[
                Attachment(kb_id="", target="workspace", workspace="shop", mode="search"),
                Attachment(kb_id="", target="role", role="reviewer"),
            ],
        )
        assert hints.visible("shop", "builder") == {kb.id: "search"}
        assert hints.visible("other", "reviewer") == {kb.id: "hints"}
        assert hints.visible("shop", "reviewer") == {kb.id: "hints"}
        assert hints.visible("other", "builder") == {}
        # Search-only gives no hints.
        assert hints.prepare_start("s1", "roll back a release", "shop", "builder") == []


class TestHints:
    def test_start_layer_after_memory_and_no_repeats(self, home, with_embeddings, docs):
        st, kb = _indexed(docs)
        got = hints.prepare_start("s2", "how do I roll back a release of shop-api", None, "")
        assert got and "Rolling back" in got[0].chunk.heading
        layers = build_layers(PromptContext(session_id="s2"))
        layer = next(x for x in layers if x.key == "knowledge")
        assert "## Related docs" in layer.text and f"[kb:{got[0].chunk.id}]" in layer.text
        assert "go with the memory" in layer.text
        assert st.get_document(got[0].document.id).hinted == 1
        again = hints.for_message("s2", "roll back a release")
        assert got[0].chunk.id not in {h.chunk.id for h in again}
        hints.forget("s2")
        assert "knowledge" not in [x.key for x in build_layers(PromptContext(session_id="s2"))]

    def test_disabled(self, home, with_embeddings, docs):
        _indexed(docs)
        s = ksettings.load()
        s.enabled = False
        ksettings.save(s)
        assert hints.prepare_start("s3", "roll back a release", None, "") == []


class TestTools:
    def test_list_search_read(self, home, with_embeddings, docs):
        st, kb = _indexed(docs)
        list_kb, search_kb, read_kb, add_to_kb = make_knowledge_tools(None, "s4", "shop", "builder")
        listing = list_kb()
        assert f"- {kb.id}: Team notes (3 documents, takes notes (reviewed))" in listing
        out = search_kb(query="verify webhook signature raw body")
        assert "[kb:team-notes#" in out and "About Stripe webhooks." in out
        ref = out.split("[", 1)[1].split("]", 1)[0]
        text = read_kb(id=ref)
        assert text.startswith("Stripe webhooks · Team notes · ")
        assert "raw request body" in text and "▶" in text
        assert st.get_document(st.get_chunk(ref).document_id).opened == 1
        assert search_kb(query="x", kb="nope").startswith("No knowledge base 'nope'")
        assert read_kb(id="kb:missing#1").startswith("No knowledge base chunk")

    def test_unattached_kb_not_readable(self, home, with_embeddings, docs):
        st, kb = _indexed(docs, attach=[Attachment(kb_id="", target="workspace", workspace="a")])
        _, _, read_kb, _ = make_knowledge_tools(None, "s5", "b", "")
        ch = st.chunks_of(st.documents(kb.id)[0][0].id)[0]
        assert "can't use" in read_kb(id=f"kb:{ch.id}")

    def test_add_note_held_then_approved(self, home, with_embeddings, docs):
        st, kb = _indexed(docs)
        *_, add_to_kb = make_knowledge_tools(None, "s6", "shop", "")
        search_kb = make_knowledge_tools(None, "s7", "shop", "")[1]
        msg = add_to_kb(
            kb="Team notes",
            title="Payments sandbox limits",
            text="The sandbox allows 25 requests a second; bursts above that get 429.",
        )
        assert "waits for the user's approval" in msg
        doc_id = msg.split("[kb:", 1)[1].split("]", 1)[0]
        doc = st.get_document(doc_id)
        assert doc.state == "held" and doc.author == "agent:agent" and doc.session_id == "s6"
        # Held notes aren't found by other agents.
        assert "Payments sandbox" not in search_kb(query="sandbox requests a second 429")
        st.set_document_state(doc_id, "active")
        assert "Payments sandbox" in search_kb(query="sandbox requests a second 429")

    def test_add_note_rules(self, home, with_embeddings, docs):
        st, kb = _indexed(docs, additions="use")
        *_, add_to_kb = make_knowledge_tools(None, "s8", "", "")
        # Near-copy of an existing chunk.
        dup = add_to_kb(
            kb=kb.id,
            title="Stripe webhooks › Verifying signatures",
            text="Always verify the signature with the raw request body, never the "
            "parsed JSON, or verification fails.",
        )
        assert "already says this" in dup
        # A correction points at an existing document.
        target = next(d for d in st.documents(kb.id)[0] if d.path == "webhooks.md")
        ok = add_to_kb(
            kb=kb.id,
            title="Webhook secret rotation",
            text="Secrets rotate every 90 days now.",
            about=target.id,
        )
        assert ok.startswith("Added [kb:") and "approval" not in ok
        assert [n.title for n in st.corrections_for(target.id)] == ["Webhook secret rotation"]
        assert "isn't a document" in add_to_kb(kb=kb.id, title="t", text="x", about="kb:zzz#1")
        assert add_to_kb(kb="", title="t", text="x").startswith("Say which")
        s = ksettings.load()
        s.max_additions = 1
        ksettings.save(s)
        assert "already added 1" in add_to_kb(kb=kb.id, title="Another", text="Something new.")
        st.update_kb(kb.id, agent_additions="off")
        assert "doesn't take additions" in add_to_kb(kb=kb.id, title="t", text="y")


class TestSessions:
    @pytest.mark.asyncio
    async def test_session_gets_tools_hints_and_note(self, home, mgr, with_embeddings, docs):
        _indexed(docs)
        session = await mgr.start(mode="assistant", system_prompt="Help me roll back a release")
        names = {
            getattr(t, "tool_name", "") for t in session._agent.tool_registry.registry.values()
        }
        assert {"list_kb", "search_kb", "read_kb", "add_to_kb"} <= names
        assert "## Related docs" in session._agent.system_prompt

        sent: list[str] = []

        async def capture(s, agent, message):
            sent.append(message)

        mgr._run_agent = capture
        await mgr.send(session.id, "and how do we verify stripe webhook signatures?")
        await session._task
        assert "[Related docs for this message." in sent[0]
        events = [e for e in session._history if e.type == "memory"]
        assert events[-1].data["kind"] == "kb_hints"
        await mgr.stop(session.id)
        assert session.id not in hints._start


class TestAPI:
    @pytest.mark.asyncio
    async def test_create_index_browse(self, client, with_embeddings, docs):
        r = await client.post(
            "/api/knowledge",
            json={
                "name": "Settings",
                "description": "d",
                "sources": [{"kind": "folder", "location": str(docs)}],
                "attachments": [{"target": "workspace", "workspace": "shop"}],
            },
        )
        assert r.status_code == 200, r.text
        kb = r.json()
        assert kb["id"] == "settings-kb"  # never shadows /api/knowledge/settings
        assert ingest.wait_idle(20)
        listing = (await client.get("/api/knowledge")).json()
        assert listing["knowledge_bases"][0]["counts"]["documents"] == 3
        docs_out = (await client.get(f"/api/knowledge/{kb['id']}/documents")).json()
        assert docs_out["total"] == 3
        d = docs_out["documents"][0]
        short = d["id"].split("/", 1)[1]
        detail = (await client.get(f"/api/knowledge/{kb['id']}/documents/{short}")).json()
        assert detail["chunks"] and detail["where"].endswith(d["path"])
        # Folder documents can't be deleted (they'd come back).
        assert (
            await client.delete(f"/api/knowledge/{kb['id']}/documents/{short}")
        ).status_code == 400
        found = (
            await client.get(f"/api/knowledge/{kb['id']}/search", params={"q": "roll back"})
        ).json()
        assert found["hits"] and found["mode"] == "hybrid"
        n = found["hits"][0]["chunk"]["id"].split("#")[1]
        chunk = (await client.get(f"/api/knowledge/{kb['id']}/chunks/{n}")).json()
        assert chunk["as_agent_sees"].startswith("Deploying shop-api")
        att = (
            await client.put(
                f"/api/knowledge/{kb['id']}/attachments",
                json=[{"target": "role", "role": "reviewer", "mode": "search"}],
            )
        ).json()
        assert att[0]["role"] == "reviewer" and att[0]["workspace"] == ""
        bad = await client.put(
            f"/api/knowledge/{kb['id']}/attachments", json=[{"target": "workspace"}]
        )
        assert bad.status_code == 400
        assert (await client.put(f"/api/knowledge/{kb['id']}", json={"name": "Notes"})).json()[
            "name"
        ] == "Notes"
        assert (await client.get("/api/knowledge/targets")).status_code == 200
        assert (await client.delete(f"/api/knowledge/{kb['id']}")).json() == {"ok": True}
        assert (await client.get(f"/api/knowledge/{kb['id']}")).status_code == 404

    @pytest.mark.asyncio
    async def test_upload_notes_and_review(self, client, with_embeddings):
        kb = (await client.post("/api/knowledge", json={"name": "Uploads"})).json()
        r = await client.post(
            f"/api/knowledge/{kb['id']}/upload",
            params={"name": "../guide.md"},
            content=b"# Guide\n\nUploaded guide text.",
        )
        assert r.json()["name"] == "guide.md"
        assert (
            await client.post(
                f"/api/knowledge/{kb['id']}/upload", params={"name": "x.exe"}, content=b"MZ"
            )
        ).status_code == 400
        assert ingest.wait_idle(20)
        docs = (await client.get(f"/api/knowledge/{kb['id']}/documents")).json()["documents"]
        assert [d["title"] for d in docs] == ["Guide"] and docs[0]["source_kind"] == "upload"
        short = docs[0]["id"].split("/", 1)[1]
        assert (await client.delete(f"/api/knowledge/{kb['id']}/documents/{short}")).json()["ok"]

        # Your own notes are in use at once; an agent's waits for review.
        mine = (
            await client.post(
                f"/api/knowledge/{kb['id']}/notes", json={"title": "Mine", "text": "Written by me."}
            )
        ).json()
        assert mine["state"] == "active" and mine["author"] == "you"
        from agent_knots.knowledge.tools import add_note

        held = add_note(kb["id"], "Agent's", "An agent wrote this about queues.", author="agent:a")
        assert held.document.state == "held"
        queue = (await client.get("/api/knowledge/unapproved")).json()
        assert queue["total"] == 1 and queue["documents"][0]["text"].startswith("An agent wrote")
        short = held.document.id.split("/", 1)[1]
        edited = (
            await client.put(
                f"/api/knowledge/{kb['id']}/documents/{short}",
                json={"text": "An agent wrote this about queues. Edited."},
            )
        ).json()
        assert edited["state"] == "held"
        ok = (await client.post(f"/api/knowledge/{kb['id']}/documents/{short}/approve")).json()
        assert ok["state"] == "active"
        rej = (
            await client.post(
                f"/api/knowledge/{kb['id']}/documents/{short}/reject", json={"reason": "wrong"}
            )
        ).json()
        assert rej["state"] == "rejected" and rej["reason"] == "wrong"

    @pytest.mark.asyncio
    async def test_upload_enforces_limit_while_streaming(self, client, monkeypatch):
        from agent_knots.cockpit.web.routes import knowledge as knowledge_routes
        from agent_knots.knowledge.sources import uploads_dir

        monkeypatch.setattr(knowledge_routes, "MAX_UPLOAD", 10)
        kb = (await client.post("/api/knowledge", json={"name": "Bounded upload"})).json()

        async def chunks():
            yield b"123456"
            yield b"78901"

        r = await client.post(
            f"/api/knowledge/{kb['id']}/upload", params={"name": "large.md"}, content=chunks()
        )
        assert r.status_code == 413
        assert list(uploads_dir(kb["id"]).iterdir()) == []

    @pytest.mark.asyncio
    async def test_settings(self, client):
        out = (
            await client.put(
                "/api/knowledge/settings",
                json={"values": {"chunk_tokens": 50, "hints": {"limit": 4}}},
            )
        ).json()
        assert out["chunk_tokens"] == 100 and out["hints"]["limit"] == 4
        assert out["hints"]["cutoff"] == 0.65
        t = (await client.post("/api/knowledge/settings/test-summary", json={})).json()
        assert t["ok"]


class TestHintQuery:
    def test_task_subject_not_whole_prompt(self, home):
        from agent_knots.session.manager import _hint_query
        from agent_knots.storage import task_store
        from agent_knots.task.models import Task

        task_store().create(
            Task(
                id="T-hq-1",
                title="Add VAT calculation",
                description="VAT on each line.",
                acceptance_criteria=["Tests pass"],
            )
        )
        q = _hint_query("T-hq-1")
        assert q == "Add VAT calculation\nVAT on each line.\nTests pass"
        assert _hint_query(None) == "" and _hint_query("T-missing") == ""


class TestNoteLimits:
    @pytest.mark.asyncio
    async def test_user_notes_are_capped(self, client, with_embeddings, docs):
        from agent_knots.knowledge.tools import add_note

        s = ksettings.load()
        s.max_file_mb = 0.1  # the lowest allowed: about 100 KB
        ksettings.save(s)
        st, kb = _indexed(docs)
        assert not add_note(kb.id, "Big", "x" * 200_000, by_user=True).ok
        r = add_note(kb.id, "Small", "short", by_user=True)
        assert r.ok and r.document is not None
        local = r.document.id.split("/", 1)[1]
        res = await client.put(
            f"/api/knowledge/{kb.id}/documents/{local}", json={"text": "y" * 200_000}
        )
        assert res.status_code == 400 and "too long" in res.json()["detail"]
