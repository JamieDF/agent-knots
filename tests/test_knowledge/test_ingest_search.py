"""Extraction, chunking, indexing sources, refresh and search."""

from __future__ import annotations

import subprocess
import time

import httpx
import pytest

from agent_knots.knowledge import extract, ingest, sources
from agent_knots.knowledge import settings as ksettings
from agent_knots.knowledge.search import search
from agent_knots.knowledge.store import Attachment, Source
from agent_knots.storage import knowledge_store


def _kb_with_folder(root):
    st = knowledge_store()
    kb = st.create_kb("Team notes", "Runbooks and notes")
    st.add_source(kb.id, "folder", str(root))
    return st, kb


class TestExtract:
    def test_markdown_headings(self):
        doc = extract.extract(
            "a.md",
            b"# Title\n\nIntro.\n\n## One\n\nText one.\n\n### Deep\n\n"
            b"Deeper.\n\n```\n# not a heading\n```\n\n## Two\n\nText two.",
        )
        assert doc.title == "Title"
        heads = [s.heading for s in doc.sections]
        assert heads == ["", "One", "One › Deep", "Two"]
        assert "# not a heading" in doc.sections[2].text

    def test_html(self):
        html = (
            b"<html><head><title>T</title><script>x()</script></head><body><nav>menu</nav>"
            b"<h1>Guide</h1><p>Hello <b>there</b>.</p><h2>Setup</h2><p>Install it.</p>"
            b"<a href='/b'>b</a></body></html>"
        )
        doc = extract.extract("page.html", html)
        assert doc.title == "Guide"
        assert [s.heading for s in doc.sections] == ["", "Setup"]
        assert "menu" not in doc.text and "x()" not in doc.text
        assert extract.html_links(html.decode()) == ["/b"]

    def test_pdf(self):
        from pypdf import PdfWriter

        w = PdfWriter()
        w.add_blank_page(100, 100)
        import io

        buf = io.BytesIO()
        w.write(buf)
        doc = extract.extract("x.pdf", buf.getvalue())
        assert doc is not None and doc.sections == []

    def test_pdf_page_and_text_limits(self, monkeypatch):
        import pypdf

        calls = []

        class Page:
            def __init__(self, number):
                self.number = number

            def extract_text(self):
                calls.append(self.number)
                return "abc"

        class Reader:
            def __init__(self, _data):
                self.metadata = {"/Title": "Handbook"}
                self.pages = [Page(1), Page(2), Page(3)]

        monkeypatch.setattr(pypdf, "PdfReader", Reader)
        title, sections = extract._parse_pdf(b"pdf", max_pages=2, max_chars=5)
        assert title == "Handbook"
        assert sections == [("Page 1", "abc"), ("Page 2", "ab")]
        assert calls == [1, 2]

    def test_pdf_extraction_times_out(self, monkeypatch):
        from types import SimpleNamespace

        class PipeEnd:
            def poll(self, _timeout):
                return False

            def close(self):
                pass

        class Process:
            alive = False

            def start(self):
                self.alive = True

            def is_alive(self):
                return self.alive

            def terminate(self):
                self.alive = False

            def kill(self):
                self.alive = False

            def join(self, _timeout=None):
                pass

            def close(self):
                pass

        process = Process()
        context = SimpleNamespace(
            Pipe=lambda duplex=False: (PipeEnd(), PipeEnd()),
            Process=lambda **_kwargs: process,
        )
        monkeypatch.setattr(extract.multiprocessing, "get_context", lambda _method: context)
        assert extract._pdf("slow.pdf", b"pdf") is None

    def test_pdf_placeholder_titles(self):
        for t in ("", "untitled", "Untitled Document", "Microsoft Word - plan.docx", "x.pdf"):
            assert extract._placeholder_title(t), t
        assert not extract._placeholder_title("On-call handbook")

    def test_unsupported_and_binary(self):
        assert extract.extract("a.png", b"\x89PNG") is None
        assert extract.extract("a.txt", b"ab\x00cd") is None

    def test_chunk_sizes_and_overlap(self):
        para = " ".join(f"word{i}" for i in range(60))  # ~100 tokens
        text = "# Big\n\n## Part\n\n" + "\n\n".join([para] * 12)
        doc = extract.extract("big.md", text.encode())
        pieces = extract.chunk(doc, size=300, overlap=120)
        assert len(pieces) >= 4
        assert all(p.tokens <= 300 + 120 for p in pieces)
        assert all(p.heading == "Part" for p in pieces)

    def test_small_sections_pack_together(self):
        doc = extract.extract("s.md", b"# D\n\n## A\n\nshort a\n\n## B\n\nshort b\n")
        pieces = extract.chunk(doc, size=400)
        assert len(pieces) == 1 and "[B]" in pieces[0].text and pieces[0].heading == "A"


class TestIndexing:
    def test_folder_index_refresh_and_remove(self, home, with_embeddings, docs):
        st, kb = _kb_with_folder(docs)
        counts = ingest.index_kb(kb.id)
        assert counts["added"] == 3
        paths = sorted(d.path for d in st.documents(kb.id)[0])
        assert paths == ["notes.txt", "runbooks/deploy.md", "webhooks.md"]
        deploy = next(d for d in st.documents(kb.id)[0] if d.path == "runbooks/deploy.md")
        assert deploy.title == "Deploying shop-api"
        chunk = st.chunks_of(deploy.id)[0]
        assert chunk.heading.startswith("Deploying shop-api › Rolling back")
        assert chunk.has_embedding
        # Summaries came from the chat model, one per document.
        assert st.get_document(deploy.id).summary == "About Deploying shop-api."
        # Nothing changed: nothing re-read.
        again = ingest.index_kb(kb.id)
        assert again["unchanged"] == 3 and again["added"] == again["updated"] == 0
        # A change re-indexes that document only, keeping its id.
        time.sleep(0.01)
        (docs / "webhooks.md").write_text("# Stripe webhooks\n\nUse the raw body. Changed.\n")
        third = ingest.index_kb(kb.id)
        assert third["updated"] == 1
        # A deleted file goes.
        (docs / "notes.txt").unlink()
        assert ingest.index_kb(kb.id)["removed"] == 1
        assert st.counts(kb.id)["documents"] == 2
        assert any("Indexed" in a["title"] for a in st.activity(kb.id))

    def test_build_folder_kept_gitignore_followed(self, home, with_embeddings, docs):
        """A notes folder's own build/ section is indexed; the folder's
        .gitignore is followed, minus negations."""
        (docs / "build").mkdir()
        (docs / "build" / "release.md").write_text("# Release\n\nReleases go out on Tuesdays.")
        (docs / "out").mkdir()
        (docs / "out" / "gen.md").write_text("# Generated\n\nIgnore me.")
        (docs / ".gitignore").write_text("out/\n!keep.md\n")
        (docs / "keep.md").write_text("# Keep\n\nKept.")
        st, kb = _kb_with_folder(docs)
        ingest.index_kb(kb.id)
        paths = {d.path for d in st.documents(kb.id)[0]}
        assert "build/release.md" in paths and "keep.md" in paths
        assert "out/gen.md" not in paths and "node_modules/junk.md" not in paths

    def test_folder_source_skips_symlink_files_and_directories(self, home, tmp_path):
        outside = tmp_path / "outside"
        outside.mkdir()
        secret = outside / "secret.md"
        secret.write_text("# Secret\n\nThis should not be indexed.")
        docs = tmp_path / "docs"
        docs.mkdir()
        (docs / "linked.md").symlink_to(secret)
        (docs / "linked-dir").symlink_to(outside, target_is_directory=True)

        src = Source(id="s", kb_id="kb", kind="folder", location=str(docs))
        items = sources._folder(docs, src, 1024 * 1024)
        assert items == []

    def test_folder_item_rechecks_path_before_reading(self, home, tmp_path):
        docs = tmp_path / "docs"
        docs.mkdir()
        item_path = docs / "notes.md"
        item_path.write_text("# Notes\n\nSafe at first.")
        src = Source(id="s", kb_id="kb", kind="folder", location=str(docs))
        item = sources._folder(docs, src, 1024 * 1024)[0]
        item_path.unlink()
        secret = tmp_path / "secret.md"
        secret.write_text("# Secret\n\nDo not read.")
        item_path.symlink_to(secret)

        with pytest.raises(OSError):
            item.read()

    def test_touch_same_content(self, home, with_embeddings, docs):
        st, kb = _kb_with_folder(docs)
        ingest.index_kb(kb.id)
        p = docs / "notes.txt"
        p.write_text(p.read_text())  # new mtime, same bytes
        assert ingest.index_kb(kb.id)["unchanged"] == 3

    def test_missing_folder_is_reported(self, home, with_embeddings, tmp_path):
        st = knowledge_store()
        kb = st.create_kb("Gone")
        src = st.add_source(kb.id, "folder", str(tmp_path / "nope"))
        ingest.index_kb(kb.id)
        assert "not found" in st.get_source(src.id).error

    def test_embeddings_down_then_filled(self, home, with_embeddings, docs):
        with_embeddings.down = True
        st, kb = _kb_with_folder(docs)
        ingest.index_kb(kb.id)
        assert st.counts(kb.id)["unembedded"] > 0
        with_embeddings.down = False
        assert ingest.embed_missing(st) > 0
        assert st.counts(kb.id)["unembedded"] == 0

    def test_queue_runs_in_background(self, home, with_embeddings, docs):
        st, kb = _kb_with_folder(docs)
        ingest.queue(kb.id)
        assert ingest.wait_idle(20)
        assert st.counts(kb.id)["documents"] == 3

    def test_due_for_refresh(self, home, docs):
        st, kb = _kb_with_folder(docs)
        s = ksettings.load()
        assert ingest.due_kbs(st, s) == [kb.id]
        for src in st.sources(kb.id):
            st.set_source_state(src.id, {})
        assert ingest.due_kbs(st, s) == []
        assert ingest.due_kbs(st, s, now=time.time() + 7 * 3600) == [kb.id]


class TestRepoAndWeb:
    def test_repo_path(self, home, with_embeddings, tmp_path):
        from agent_knots.project.models import Project
        from agent_knots.storage import project_store

        repo = tmp_path / "repo"
        (repo / "docs").mkdir(parents=True)
        (repo / "docs" / "api.md").write_text("# API\n\nThe API uses tokens.\n")
        (repo / "src.py").write_text("print('x')\n")

        def run(*a):
            subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)

        run("init", "-q", "-b", "main")
        run("-c", "user.email=a@b", "-c", "user.name=a", "add", ".")
        run("-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "init")
        # Uncommitted edits are not indexed: the default branch is.
        (repo / "docs" / "draft.md").write_text("# Draft\n\nnot yet\n")
        project_store().create(
            Project(id="shop", name="shop", repository=str(repo), default_branch="main")
        )
        st = knowledge_store()
        kb = st.create_kb("Shop docs")
        src = st.add_source(kb.id, "repo_path", "docs", {"workspace": "shop"})
        ingest.index_kb(kb.id)
        assert [d.path for d in st.documents(kb.id)[0]] == ["docs/api.md"]
        assert st.get_source(src.id).state["commit"]

    def test_web_crawl(self, home, with_embeddings, monkeypatch):
        pages = {
            "/docs/": "<h1>Home</h1><p>Welcome to the docs.</p><a href='guide'>g</a>"
            "<a href='/elsewhere'>x</a><a href='https://other.test/'>o</a>",
            "/docs/guide": "<h1>Guide</h1><p>Install with pip.</p><a href='deep'>d</a>",
            "/docs/deep": "<h1>Deep</h1><p>Too deep.</p>",
        }
        hits: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            hits.append(request.url.path)
            if request.url.path == "/robots.txt":
                return httpx.Response(404)
            if request.headers.get("if-none-match") == '"v1"':
                return httpx.Response(304)
            body = pages.get(request.url.path)
            if body is None:
                return httpx.Response(404)
            return httpx.Response(
                200, text=body, headers={"content-type": "text/html", "etag": '"v1"'}
            )

        monkeypatch.setattr(sources, "_transport", httpx.MockTransport(handler))
        monkeypatch.setattr(sources, "_addresses", lambda host: ["93.184.216.34"])
        st = knowledge_store()
        kb = st.create_kb("Site")
        st.add_source(kb.id, "url", "https://docs.test/docs/", {"depth": 1})
        ingest.index_kb(kb.id)
        titles = sorted(d.title for d in st.documents(kb.id)[0])
        assert titles == ["Guide", "Home"]
        assert "/elsewhere" not in hits
        # Second crawl: 304s keep both pages without re-indexing.
        counts = ingest.index_kb(kb.id)
        assert counts["unchanged"] == 2 and counts["removed"] == 0


class TestCrawlerSafety:
    def _site(self, monkeypatch, addrs, pages):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/robots.txt":
                return httpx.Response(404)
            if request.url.path == "/jump":
                return httpx.Response(302, headers={"location": "http://inside.test/secret"})
            body = pages.get(f"{request.url.host}{request.url.path}")
            if body is None:
                return httpx.Response(404)
            return httpx.Response(200, text=body, headers={"content-type": "text/html"})

        monkeypatch.setattr(sources, "_transport", httpx.MockTransport(handler))
        monkeypatch.setattr(sources, "_addresses", lambda host: [addrs[host]])

    def test_private_addresses_refused_unless_allowed(self, home, with_embeddings, monkeypatch):
        self._site(
            monkeypatch,
            {"inside.test": "169.254.169.254", "lan.test": "192.168.1.5", "pub.test": "8.8.8.8"},
            {
                "lan.test/wiki/": "<h1>Wiki</h1><p>Internal.</p>",
                "inside.test/secret": "<h1>Secret</h1><p>Keys.</p>",
            },
        )
        st = knowledge_store()
        kb = st.create_kb("Web")
        refused = st.add_source(kb.id, "url", "http://lan.test/wiki/")
        ingest.index_kb(kb.id)
        assert "private or local" in st.get_source(refused.id).error
        assert st.documents(kb.id)[0] == []
        st.delete_source(refused.id)
        st.add_source(kb.id, "url", "http://lan.test/wiki/", {"allow_private": True})
        ingest.index_kb(kb.id)
        assert [d.title for d in st.documents(kb.id)[0]] == ["Wiki"]

    def test_redirect_to_private_address_not_followed(self, home, with_embeddings, monkeypatch):
        self._site(
            monkeypatch,
            {"inside.test": "127.0.0.1", "pub.test": "8.8.8.8"},
            {"inside.test/secret": "<h1>Secret</h1><p>Keys.</p>"},
        )
        st = knowledge_store()
        kb = st.create_kb("Web")
        st.add_source(kb.id, "url", "http://pub.test/jump")
        ingest.index_kb(kb.id)
        assert st.documents(kb.id)[0] == []

    def test_page_and_robots_responses_are_bounded(self, monkeypatch):
        hits = []

        def handler(request):
            hits.append(request.url.path)
            return httpx.Response(200, content=b"x" * 6)

        monkeypatch.setattr(sources, "_transport", httpx.MockTransport(handler))
        monkeypatch.setattr(sources, "_addresses", lambda host: ["8.8.8.8"])
        monkeypatch.setattr(sources, "MAX_ROBOTS_BYTES", 5)
        with sources._client() as client:
            budget = sources._CrawlBudget(10, time.monotonic() + 10)
            assert sources._robots(client, "https://docs.test/", False, budget) is None
            with pytest.raises(sources.SourceError, match="response exceeds"):
                sources._get(client, "https://docs.test/page", False, 5, budget)
        assert hits == ["/robots.txt", "/page"]

    def test_crawl_has_request_and_total_content_limits(self, home, monkeypatch):
        st = knowledge_store()
        kb = st.create_kb("Bounded crawl")
        src = st.add_source(kb.id, "url", "https://docs.test/docs/")
        hits = []

        def handler(request):
            hits.append(request.url.path)
            if request.url.path == "/robots.txt":
                return httpx.Response(404)
            return httpx.Response(200, text="<h1>Home</h1>",
                                  headers={"content-type": "text/html"})

        monkeypatch.setattr(sources, "_transport", httpx.MockTransport(handler))
        monkeypatch.setattr(sources, "_addresses", lambda host: ["8.8.8.8"])
        monkeypatch.setattr(sources, "MAX_CRAWL_REQUESTS", 1)
        with pytest.raises(sources.CrawlLimitError, match="request limit"):
            sources._crawl(src, max_bytes=1024, max_pages=10)
        assert hits == ["/robots.txt"]

        hits.clear()
        monkeypatch.setattr(sources, "MAX_CRAWL_REQUESTS", 10)
        monkeypatch.setattr(sources, "MAX_CRAWL_BYTES", 5)
        with pytest.raises(sources.CrawlLimitError, match="total-content limit"):
            sources._crawl(src, max_bytes=1024, max_pages=10)
        assert hits == ["/robots.txt", "/docs/"]

        monkeypatch.setattr(sources, "MAX_CRAWL_SECONDS", 0)
        with pytest.raises(sources.CrawlLimitError, match="time limit"):
            sources._crawl(src, max_bytes=1024, max_pages=10)


class TestSearch:
    def test_hybrid_search_and_per_doc_cap(self, home, with_embeddings, docs):
        st, kb = _kb_with_folder(docs)
        ingest.index_kb(kb.id)
        r = search(st, "how do I roll back a release", [kb.id], limit=5, cutoff=0.0)
        assert r.mode == "hybrid"
        assert r.hits[0].document.path == "runbooks/deploy.md"
        assert "Rolling back" in r.hits[0].chunk.heading
        # Unknown or unattached ids find nothing.
        assert search(st, "roll back", ["nope"]).hits == []

    def test_long_request_passes_on_similarity(self, home, with_embeddings, docs, monkeypatch):
        """With a reranker, a chunk the cross-encoder scores near zero
        still passes when its similarity clears the plain cut-off."""
        from agent_knots.memory import models
        from agent_knots.memory import settings as msettings

        ms = msettings.load()
        ms.reranker = msettings.Endpoint(api="tei", url="http://models.test:8091", model="r")
        msettings.save(ms)
        st, kb = _kb_with_folder(docs)
        ingest.index_kb(kb.id)
        monkeypatch.setattr(models, "rerank", lambda ep, q, texts, cap=0: [0.0] * len(texts))
        r = search(st, "roll back a release", [kb.id], limit=3)
        assert r.mode == "hybrid+rerank"
        assert r.hits and r.hits[0].document.path == "runbooks/deploy.md"
        # Nothing similar enough: nothing passes.
        s = ksettings.load()
        s.hints.cutoff = 0.99
        ksettings.save(s)
        assert search(st, "roll back a release", [kb.id], limit=3).hits == []

    def test_keyword_only_without_embeddings(self, home, docs):
        st, kb = _kb_with_folder(docs)
        ingest.index_kb(kb.id)
        r = search(st, "signature raw body", [kb.id], cutoff=0.0)
        assert r.mode == "keyword" and r.hits[0].document.path == "webhooks.md"

    def test_disabled_kb_not_searched(self, home, with_embeddings, docs):
        st, kb = _kb_with_folder(docs)
        ingest.index_kb(kb.id)
        st.update_kb(kb.id, enabled=False)
        assert search(st, "roll back", [kb.id], cutoff=0.0).hits == []

    def test_attachment_rules(self):
        a = Attachment(kb_id="k", target="workspace_role", workspace="shop", role="reviewer")
        assert a.applies("shop", "reviewer") and not a.applies("shop", "builder")
        assert not a.applies("other", "reviewer")
        lead = Attachment(kb_id="k", target="lead")
        assert (
            lead.applies("", "lead") and lead.applies("shop", "lead") and not lead.applies("", "")
        )
        assert Attachment(kb_id="k", target="everywhere").applies("", "")
