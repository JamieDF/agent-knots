"""The memory store, hybrid search and the save path (duplicates, approval)."""

from __future__ import annotations

import pytest

from agent_knots.memory import service
from agent_knots.memory import settings as msettings
from agent_knots.memory.search import embed_missing, search
from agent_knots.memory.store import KEEP_SOURCES, SourceIn, fts_query
from agent_knots.storage import memory_store


def _src(session: str = "s1", who: str = "agent:ada") -> SourceIn:
    return SourceIn(who=who, session_id=session, label="Fix tests", quote="said so")


class TestStore:
    def test_create_get_and_counts(self):
        st = memory_store()
        m = st.create("Run pytest through uv", "Use uv run pytest.", ["never the system python"],
                      kind="howto", source=_src())
        assert m.id == "m-1" and m.kind == "howto" and m.in_use
        assert st.get("m-1").points == ["never the system python"]
        assert st.create("Second", kind="nonsense").kind == "fact"
        assert st.counts()["total"] == 2 and st.counts()["unapproved"] == 2

    def test_versions_restore_and_text_change_drops_vector(self):
        st = memory_store()
        m = st.create("Use pip", embedding=[1.0, 0.0], embed_model="x")
        assert st.get(m.id).has_embedding
        st.update_text(m.id, hint="Use uv", how="edit")
        assert not st.get(m.id).has_embedding
        versions = st.versions(m.id)
        assert [v.hint for v in versions] == ["Use uv", "Use pip"]
        assert [v.how for v in versions] == ["edit", "created"]
        st.restore(m.id, versions[1].id)
        assert st.get(m.id).hint == "Use pip"
        assert st.versions(m.id)[0].how == "restore"

    def test_sources_keep_first_and_latest(self):
        st = memory_store()
        m = st.create("A fact", source=_src("first"))
        for i in range(KEEP_SOURCES + 5):
            st.reinforce(m.id, _src(f"s{i}"))
        sources = st.sources(m.id)
        assert sources[0].kind == "first" and sources[0].session_id == "first"
        assert len(sources) == KEEP_SOURCES + 1
        assert st.get(m.id).evidence == KEEP_SOURCES + 6

    def test_reinforce_once_per_session(self):
        st = memory_store()
        m = st.create("A fact", source=_src("s1"))
        st.reinforce(m.id, _src("s2"))
        st.reinforce(m.id, _src("s2"))
        assert st.get(m.id).evidence == 2

    def test_uses_and_delete(self):
        st = memory_store()
        m = st.create("A fact")
        st.record_use([m.id], "s1", "hinted")
        st.record_use([m.id], "s1", "opened")
        st.record_use([m.id], "s2", "hinted")
        got = st.get(m.id)
        assert (got.hinted, got.opened) == (2, 1)
        assert {u["session_id"] for u in st.uses(m.id)} == {"s1", "s2"}
        assert st.usage_since(0) == {"hinted": 2, "opened": 1}
        st.delete(m.id)
        assert st.get(m.id) is None and st.uses(m.id) == [] and st.keyword_search("fact") == []

    def test_approve_puts_held_memory_in_use(self):
        st = memory_store()
        m = st.create("Held one", state="held")
        assert not m.in_use
        got = st.approve(m.id)
        assert got.approved and got.state == "active" and got.confidence == 1.0

    def test_fts_query_is_safe(self):
        assert fts_query('how do I run "tests" -- now?') == '"run" OR "tests" OR "now"'
        assert fts_query("the a of") == ""


class TestSearch:
    def test_keywords_only_without_embeddings(self):
        st = memory_store()
        st.create("Running pytest needs uv sync --all-extras first", kind="howto")
        st.create("Jamie commits as Jamie")
        res = search(st, "pytest fails", limit=5, cutoff=0.5)
        assert res.mode == "keyword"
        assert [h.memory.hint for h in res.hits] == ["Running pytest needs uv sync --all-extras first"]

    def test_hybrid_ranks_and_cuts(self, with_embeddings):
        st = memory_store()
        for hint in ("Running pytest needs uv sync first", "Commit as Jamie with the noreply email",
                     "Playwright needs a scratch config"):
            service.save(st, hint=hint, source=_src(), saved_by="remember")
        res = search(st, "running pytest needs uv sync", limit=5, cutoff=0.5)
        assert res.mode == "hybrid"
        assert res.hits[0].memory.hint == "Running pytest needs uv sync first"
        assert res.hits[0].similarity is not None and res.hits[0].keyword_rank == 1
        assert all(h.relevance < 0.5 for h in res.below_cutoff)

    def test_falls_back_to_keywords_when_down(self, with_embeddings):
        st = memory_store()
        service.save(st, hint="Running pytest needs uv", source=_src(), saved_by="remember")
        with_embeddings.down = True
        res = search(st, "pytest", cutoff=0.5)
        assert res.mode == "keyword" and "keywords only" in res.note
        assert len(res.hits) == 1

    def test_scope_and_state(self, with_embeddings):
        st = memory_store()
        a = service.save(st, hint="uv in repo a", scope="ws-a", source=_src(), saved_by="remember")
        service.save(st, hint="uv everywhere please", source=_src(), saved_by="remember")
        assert {h.memory.hint for h in search(st, "uv", workspace="ws-b", cutoff=0).hits} == {
            "uv everywhere please"}
        assert len(search(st, "uv", workspace="ws-a", cutoff=0).hits) == 2
        st.supersede(a.memory.id, None, "changed")
        assert len(search(st, "uv", workspace="ws-a", cutoff=0).hits) == 1

    def test_confidence_and_pin_weigh_in(self, with_embeddings):
        st = memory_store()
        low = st.create("deploy with make deploy", confidence=0.1)
        high = st.create("deploy with make release", confidence=1.0)
        embed_missing(st)
        hits = search(st, "deploy with make", cutoff=0).hits
        assert hits[0].memory.id == high.id
        st.set_pinned(low.id, True)
        st.adjust_confidence(low.id, 0.9)
        assert search(st, "deploy with make", cutoff=0).hits[0].memory.id == low.id

    def test_embed_missing_fills_vectors(self, with_embeddings):
        st = memory_store()
        st.create("no vector yet")
        assert embed_missing(st) == 1
        assert st.get("m-1").has_embedding and st.get("m-1").embed_model == "fake-bge"
        assert embed_missing(st) == 0

    def test_openai_and_cohere_shapes(self, fake_models):
        s = msettings.load()
        s.embeddings = msettings.Endpoint(api="openai", url="http://x/v1/embeddings", model="m")
        s.reranker = msettings.Endpoint(api="cohere", url="http://x", model="r")
        msettings.save(s)
        st = memory_store()
        service.save(st, hint="pytest needs uv", source=_src(), saved_by="remember")
        service.save(st, hint="commit as Jamie", source=_src(), saved_by="remember")
        res = search(st, "pytest uv", cutoff=0.5)
        assert res.mode == "hybrid+rerank"
        assert [h.memory.hint for h in res.hits] == ["pytest needs uv"]
        assert "/v1/embeddings" in fake_models.calls and "/v1/rerank" in fake_models.calls

    def test_reranker_scores_have_their_own_cutoff(self, with_embeddings, monkeypatch):
        from agent_knots.memory import models
        s = msettings.load()
        s.reranker = msettings.Endpoint(api="tei", url="http://x")
        s.hints.cutoff, s.hints.rerank_cutoff = 0.6, 0.01
        msettings.save(s)
        st = memory_store()
        service.save(st, hint="pytest needs uv", source=_src(), saved_by="remember")
        service.save(st, hint="commit as Jamie", source=_src(), saved_by="remember")
        # A cross-encoder scores a relevant memory far under 0.6.
        monkeypatch.setattr(models, "rerank", lambda ep, q, texts, cap=240: [
            0.05 if "pytest" in t else 0.0005 for t in texts])
        res = search(st, "write a test")
        assert res.cutoff == 0.01 and [h.memory.hint for h in res.hits] == ["pytest needs uv"]
        assert [h.memory.hint for h in res.below_cutoff] == ["commit as Jamie"]

    def test_judge_sees_a_memory_still_waiting_for_its_vector(self, with_embeddings):
        st = memory_store()
        st.create("Local dev uses SQLite for shop-api")   # saved while embeddings were down
        cand = service.Candidate("Local dev uses Postgres for shop-api")
        vec = service.embedding_for(cand.text())[0]
        assert "m-1" in [m.id for m, sim in service.closest(st, cand, vec, "") if sim >= service.RELATED]


class TestSave:
    def test_repeat_adds_source_not_duplicate(self, with_embeddings):
        st = memory_store()
        first = service.save(st, hint="Commit as Jamie", summary="Use the noreply email.",
                             source=_src("s1"), saved_by="remember")
        again = service.save(st, hint="Commit as Jamie", summary="Use the noreply email.",
                             source=_src("s2"), saved_by="curator")
        assert again.outcome == "repeat" and again.memory.id == first.memory.id
        assert again.memory.evidence == 2 and again.memory.confidence > first.memory.confidence
        assert st.counts()["total"] == 1
        assert "Already remembered" in again.message()

    def test_repeat_without_embeddings_needs_same_hint(self):
        st = memory_store()
        service.save(st, hint="Commit as Jamie", source=_src("s1"), saved_by="remember")
        assert service.save(st, hint="commit as jamie", source=_src("s2"),
                            saved_by="remember").outcome == "repeat"
        assert service.save(st, hint="Commit with the bot", source=_src("s3"),
                            saved_by="remember").outcome == "added"

    def test_update_id_makes_a_version(self, with_embeddings):
        st = memory_store()
        m = service.save(st, hint="Commit as Jamie", source=_src("s1"), saved_by="remember").memory
        up = service.save(st, hint="Commit as Jamie, noreply email", source=_src("s2"),
                          saved_by="remember", update_id=m.id)
        assert up.outcome == "updated" and up.memory.has_embedding
        assert [v.how for v in st.versions(m.id)] == ["adds detail", "created"]
        assert len(st.sources(m.id)) == 2

    def test_update_id_cannot_change_approved_or_other_workspace_memories(self, with_embeddings):
        st = memory_store()
        approved = service.save(
            st, hint="Use uv for installs", source=SourceIn(who="you", project_id="ws-a"),
            saved_by="you",
        ).memory
        with pytest.raises(ValueError, match="approved by the user"):
            service.save(
                st, hint="Use pip for installs",
                source=SourceIn(who="agent:ada", session_id="s2", project_id="ws-a"),
                saved_by="remember", update_id=approved.id,
            )
        assert st.get(approved.id).hint == approved.hint and st.get(approved.id).approved

        local = service.save(
            st, hint="Use uv in this repo",
            source=SourceIn(who="agent:ada", session_id="s3", project_id="ws-a"),
            saved_by="remember", scope="ws-a",
        ).memory
        with pytest.raises(ValueError, match="same workspace"):
            service.save(
                st, hint="Use pip in this repo",
                source=SourceIn(who="agent:ada", session_id="s4", project_id="ws-b"),
                saved_by="remember", update_id=local.id,
            )
        assert st.get(local.id).hint == local.hint and st.get(local.id).scope == "ws-a"

    def test_update_id_enforces_hold_and_records_current_provenance(self, with_embeddings):
        st = memory_store()
        settings = msettings.load()
        original = service.save(
            st, hint="Use uv for installs",
            source=SourceIn(who="agent:ada", session_id="s1", project_id="ws-a"),
            saved_by="remember", scope="ws-a", settings=settings,
        ).memory
        settings.approval["remember"] = "hold"
        updated = service.save(
            st, hint="Use uv run for installs",
            source=SourceIn(who="agent:ada", session_id="s2", project_id="ws-a"),
            saved_by="remember", update_id=original.id, settings=settings,
        )
        assert updated.memory.state == "held" and not updated.memory.approved
        assert st.first_sources([original.id])[original.id].session_id == "s2"
        assert any(source.kind == "update" and source.session_id == "s1"
                   for source in st.sources(original.id))
        from agent_knots.memory.tools import source_text
        assert "last updated by agent ada" in source_text(updated.memory)
        from agent_knots.memory import conflicts
        conflicts.apply_undo(st, updated.undo)
        restored = st.get(original.id)
        assert restored.hint == original.hint and restored.state == original.state
        assert st.first_sources([original.id])[original.id].session_id == "s1"
        same_session = service.save(
            st, hint="Use uv run for installs",
            source=SourceIn(who="agent:ada", session_id="s1", project_id="ws-a"),
            saved_by="remember", update_id=original.id, settings=settings,
        )
        assert same_session.outcome == "updated"
        assert st.first_sources([original.id])[original.id].session_id == "s1"

    def test_approval_setting_holds(self):
        s = msettings.load()
        s.approval["remember"] = "hold"
        msettings.save(s)
        st = memory_store()
        held = service.save(st, hint="Maybe true", source=_src(), saved_by="remember").memory
        assert held.state == "held" and not held.in_use
        yours = service.save(st, hint="You said so", source=SourceIn(who="you"), saved_by="you").memory
        assert yours.state == "active" and yours.approved and yours.confidence == 1.0

    def test_settings_round_trip_and_clamp(self):
        s = msettings.from_dict({"hints": {"limit": 99, "cutoff": 3}, "approval": {"curator": "bad"},
                                 "embeddings": {"api": "weird", "url": "http://x"}})
        assert s.hints.limit == 20 and s.hints.cutoff == 1.0
        assert s.approval["curator"] == "use" and s.embeddings.api == "tei"
        assert msettings.from_dict(s.to_dict()) == s


class TestEndpointValidation:
    def test_private_hosts_require_explicit_permission(self, monkeypatch):
        from agent_knots.memory import models

        monkeypatch.setattr(models, "_addresses", lambda host, port: ["192.168.1.20"])
        with pytest.raises(ValueError, match="private or non-public"):
            models.validate_endpoint_url("http://models.lan:8090")
        models.validate_endpoint_url("http://models.lan:8090", allow_private=True)
        models.validate_endpoint_url("http://100.64.1.2", allow_private=True)
        with pytest.raises(ValueError, match="private or non-public"):
            models.validate_endpoint_url("http://169.254.169.254", allow_private=True)

    def test_endpoint_url_and_public_key_transport_are_restricted(self, monkeypatch):
        from agent_knots.memory import models

        monkeypatch.setattr(models, "_addresses", lambda host, port: ["8.8.8.8"])
        with pytest.raises(ValueError, match="HTTP\\(S\\) URL"):
            models.validate_endpoint_url("file:///etc/passwd")
        with pytest.raises(ValueError, match="query or fragment"):
            models.validate_endpoint_url("https://models.example?token=secret")
        with pytest.raises(ValueError, match="HTTPS is required"):
            models.validate_endpoint_url("http://models.example", api_key="secret")
        models.validate_endpoint_url("https://models.example", api_key="secret")

    def test_unresolvable_endpoint_is_rejected(self, monkeypatch):
        import socket

        from agent_knots.memory import models

        def fail_resolution(host, port):
            raise socket.gaierror("not found")

        monkeypatch.setattr(models, "_addresses", fail_resolution)
        with pytest.raises(ValueError, match="could not be resolved"):
            models.validate_endpoint_url("https://missing.example")

    def test_model_calls_revalidate_saved_endpoint(self):
        from agent_knots.memory import models

        endpoint = msettings.Endpoint(url="http://127.0.0.1:8090")
        with pytest.raises(models.ModelError, match="private or non-public"):
            models.embed(endpoint, ["test"])
