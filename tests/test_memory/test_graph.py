"""Stage 4: the knowledge graph."""

from __future__ import annotations

import pytest

from agent_knots.memory import conflicts, graph, search, service
from agent_knots.memory.service import Decision
from agent_knots.memory.store import SourceIn
from agent_knots.storage import memory_store


def _src(session="s1", project="", task=""):
    return SourceIn(who="curator", session_id=session, project_id=project, task_id=task, label=session)


def _save(st, hint, session="s1", **kw):
    kw.setdefault("saved_by", "curator")
    return service.save(st, hint=hint, source=_src(session, kw.pop("project", "")), **kw)


USES_UV = {"entities": [{"name": "agent-knots", "type": "repo"}, {"name": "uv", "type": "tool"}],
           "relations": [{"from": "agent-knots", "rel": "uses", "to": "uv"}]}


class TestEntities:
    def test_free_entities_cost_nothing(self):
        st = memory_store()
        m = _save(st, "Config lives in src/agent_knots/config.py", project="ws-a").memory
        types = {(e["name"], e["type"]) for e in graph.list_entities(st)}
        assert ("src/agent_knots/config.py", "file") in types and ("ws-a", "workspace") in types
        assert graph.memories_for(st, [graph.find(st, "ws-a").id]) == [m.id]

    def test_aliases_match_names_and_relations_link(self):
        st = memory_store()
        _save(st, "This repo uses uv", **USES_UV)
        _save(st, "Run uv sync before tests", session="s2",
              entities=[{"name": "`UV`", "type": "tool"}])
        uv = graph.find(st, "uv")
        assert uv.mentions == 2 and len([e for e in graph.list_entities(st) if e["type"] == "tool"]) == 1
        (edge,) = graph.edges_for(st, [uv.id])
        assert edge.rel == "uses" and graph.get(st, edge.src).name == "agent-knots"

    def test_embedding_match(self, with_embeddings):
        st = memory_store()
        _save(st, "a", entities=[{"name": "package manager uv", "type": "tool"}])
        _save(st, "b", session="s2", entities=[{"name": "uv package manager", "type": "tool"}])
        tools = [e for e in graph.list_entities(st) if e["type"] == "tool"]
        assert len(tools) == 1
        assert set(graph.aliases(st, tools[0]["id"])) == {"package manager uv", "uv package manager"}


class TestEdgesFollowMemories:
    def test_replaced_memory_ends_its_edges(self):
        st = memory_store()
        old = _save(st, "This repo uses pip", entities=[{"name": "agent-knots"}, {"name": "pip"}],
                    relations=[{"from": "agent-knots", "rel": "uses", "to": "pip"}]).memory
        _save(st, "This repo uses uv now", session="s2", change="clear", said_by_user=True,
              judge=lambda c, n: Decision("contradicts", old.id, "unclear"), **USES_UV)
        edges = {e.rel + ">" + graph.get(st, e.dst).name: e for e in graph.edges_for(st, [graph.find(st, "agent-knots").id])}
        assert edges["uses>pip"].valid_until is not None
        assert edges["uses>uv"].valid_until is None
        assert "no longer true since" in graph.about_text(st, "agent-knots")

    def test_conflict_contests_then_settles(self):
        st = memory_store()
        old = _save(st, "This repo uses pip", entities=[{"name": "agent-knots"}, {"name": "pip"}],
                    relations=[{"from": "agent-knots", "rel": "uses", "to": "pip"}]).memory
        new = _save(st, "This repo uses uv", session="s2",
                    judge=lambda c, n: Decision("contradicts", old.id, "unclear"), **USES_UV).memory
        by_mem = {e.memory_id: e for e in graph.edges_for(st, [graph.find(st, "agent-knots").id])}
        assert by_mem[old.id].contested and by_mem[new.id].contested
        conflicts.settle(st, st.conflicts()[0], "take_new")
        by_mem = {e.memory_id: e for e in graph.edges_for(st, [graph.find(st, "agent-knots").id])}
        assert by_mem[old.id].valid_until is not None and not by_mem[new.id].contested

    def test_delete_removes_links(self):
        st = memory_store()
        m = _save(st, "This repo uses uv", **USES_UV).memory
        st.delete(m.id)
        assert graph.edges_for(st, [graph.find(st, "uv").id]) == []
        assert graph.memories_for(st, [graph.find(st, "uv").id]) == []


class TestGraphSearch:
    def test_third_list_finds_memories_one_relation_away(self):
        st = memory_store()
        _save(st, "This repo uses uv", **USES_UV)
        b = _save(st, "Run sync before the tests", session="s2",
                  entities=[{"name": "uv", "type": "tool"}]).memory
        res = search.search(st, "how do I set up agent-knots", cutoff=0.0, limit=10)
        hit = next(h for h in res.hits if h.memory.id == b.id)
        assert hit.graph_rank is not None and hit.keyword_rank is None

    def test_memory_about_tool(self):
        from agent_knots.memory.tools import make_memory_tools
        st = memory_store()
        _save(st, "This repo uses uv", **USES_UV)
        about = next(t for t in make_memory_tools(None, "s9", None) if getattr(t, "tool_name", "") == "memory_about")
        out = about("UV")
        assert "agent-knots uses uv" in out and "This repo uses uv" in out
        assert "knows nothing" in about("kubernetes")


class TestGraphView:
    def test_starts_from_the_best_connected_and_leaves_out_loose_ones(self):
        st = memory_store()
        _save(st, "This repo uses uv", **USES_UV)
        _save(st, "Tests run with pytest", session="s2", entities=[{"name": "agent-knots", "type": "repo"},
              {"name": "pytest", "type": "tool"}], relations=[{"from": "agent-knots", "rel": "tested with", "to": "pytest"}])
        _save(st, "A loose one", session="s3", entities=[{"name": "lonely", "type": "concept"}] * 3)
        g = graph.neighbourhood(st)
        names = {n["name"] for n in g["nodes"]}
        assert graph.get(st, g["center"]).name == "agent-knots"
        assert {"uv", "pytest"} <= names and "lonely" not in names


class TestEditingEntities:
    def test_merge_and_rename(self):
        st = memory_store()
        _save(st, "a", entities=[{"name": "the cockpit"}])
        _save(st, "b", session="s2", entities=[{"name": "web UI"}])
        a, b = graph.find(st, "the cockpit"), graph.find(st, "web UI")
        out = graph.merge(st, b.id, a.id)
        assert out.mentions == 2 and graph.find(st, "web ui").id == a.id and graph.get(st, b.id) is None
        graph.rename(st, a.id, "Cockpit")
        assert graph.find(st, "cockpit").name == "Cockpit"
        with pytest.raises(ValueError):
            graph.merge(st, a.id, a.id)

    @pytest.mark.asyncio
    async def test_routes(self, client):
        st = memory_store()
        m = _save(st, "This repo uses uv", **USES_UV).memory
        g = (await client.get("/api/memory/graph")).json()
        assert {n["name"] for n in g["nodes"]} >= {"agent-knots", "uv"} and g["edges"]
        uv = graph.find(st, "uv")
        d = (await client.get(f"/api/memory/entities/{uv.id}")).json()
        assert d["memories"][0]["id"] == m.id and d["relations"][0]["src_name"] == "agent-knots"
        detail = (await client.get(f"/api/memory/{m.id}")).json()
        assert {e["name"] for e in detail["about"]} >= {"agent-knots", "uv"}
        r = await client.post(f"/api/memory/entities/{uv.id}/rename", json={"name": "Astral uv"})
        assert r.json()["entity"]["name"] == "Astral uv"
