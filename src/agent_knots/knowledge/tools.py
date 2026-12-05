"""The knowledge tools agents get: list_kb, search_kb, read_kb and
add_to_kb. Each is bound to its session, so it searches only the knowledge
bases attached to that session's workspace and role.

Agents can add notes to a knowledge base but never change what came from
the user's sources. A note goes in the knowledge base's built-in "Agent
notes" source, and by default waits for approval (Knowledge → Unapproved)
before other agents can find it.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from typing import Any

from strands.tools import tool as _tool_dec

from agent_knots.knowledge import extract, hints
from agent_knots.knowledge.ingest import make_chunks
from agent_knots.knowledge.search import search
from agent_knots.knowledge.settings import load as load_settings
from agent_knots.knowledge.store import Document, KnowledgeStore, parse_chunk_ref
from agent_knots.memory import models

TOOL_NAMES = ("list_kb", "search_kb", "read_kb", "add_to_kb")
NEAR_COPY = 0.95
READ_TOKENS = 3000


def _store() -> KnowledgeStore:
    from agent_knots.storage import knowledge_store

    return knowledge_store()


def where_from(store: KnowledgeStore, doc: Document) -> str:
    """Where a document came from, for read_kb's header."""
    src = store.get_source(doc.source_id)
    if src is None:
        return doc.path
    if src.kind == "agent":
        return f"agent note by {doc.author.removeprefix('agent:') or 'an agent'}"
    if src.kind == "url":
        return doc.path
    if src.kind == "repo_path":
        return f"{doc.path} (repo, {src.state.get('branch', 'default branch')})"
    if src.kind == "upload":
        return f"uploaded file {doc.path}"
    return f"{src.location.rstrip('/')}/{doc.path}"


def note_limit_bytes(settings: Any) -> int:
    """The most a note the user writes or edits may hold: the same limit as
    one indexed file."""
    return int(settings.max_file_mb * 1024 * 1024)


def read_text(ref: str, around: int = 1, *, include_held: bool = False) -> tuple[str, list[str]]:
    """A chunk with its neighbours, as read_kb shows it, and the chunk ids
    shown. around: how many chunks either side (0 to 3)."""
    store = _store()
    rid = parse_chunk_ref(ref)
    chunk = store.get_chunk(rid)
    doc = store.get_document(chunk.document_id if chunk else rid)
    if doc is None:
        return (
            f"No knowledge base chunk {ref!r}. Ids look like kb:<kb>#<n> or kb:<kb>/d<n>, "
            "exactly as search_kb or a hint shows them. A document re-indexed since then "
            "gets new chunk ids: search again with search_kb.",
            [],
        )
    if doc.state != "active" and not include_held:
        return f"{ref} isn't available: it's waiting for approval or was rejected.", []
    if chunk is None:
        chunk_list = store.chunks_of(doc.id, 0, 0)
        if not chunk_list:
            return f"{doc.title} has no text.", []
        chunk = chunk_list[0]
    around = max(0, min(3, around))
    parts = store.chunks_of(doc.id, chunk.position - around, chunk.position + around)
    kb = store.get_kb(doc.kb_id)
    head = [f"{doc.title} · {kb.name if kb else doc.kb_id} · {where_from(store, doc)}"]
    if doc.summary:
        head.append(doc.summary)
    head.append(
        f"Chunks {parts[0].position + 1}-{parts[-1].position + 1} of {doc.chunks}"
        f" (this one: [kb:{chunk.id}])"
    )
    body, used = [], 0
    for p in parts:
        if used + p.tokens > READ_TOKENS and body:
            break
        mark = "▶ " if p.id == chunk.id else ""
        body.append(f"--- [kb:{p.id}] {mark}{p.heading}\n{p.text}")
        used += p.tokens
    notes = [d for d in store.corrections_for(doc.id) if d.state == "active"]
    tail = []
    if notes:
        tail.append(
            "Agent notes on this document: "
            + ", ".join(f"[kb:{d.id}] {d.title}" for d in notes[:5])
        )
    if doc.about:
        tail.append(f"This note is about [kb:{doc.about}].")
    shown = [p.id for p in parts][: len(body)]
    return "\n".join(head) + "\n\n" + "\n\n".join(body) + (
        "\n\n" + "\n".join(tail) if tail else ""
    ), shown


@dataclass
class NoteResult:
    ok: bool
    message: str
    document: Document | None = None


def add_note(
    kb_id: str,
    title: str,
    text: str,
    *,
    about: str = "",
    author: str = "",
    session_id: str = "",
    task_id: str = "",
    project_id: str = "",
    by_user: bool = False,
) -> NoteResult:
    """Add a note to a knowledge base: held or in use per its setting
    (always in use when the user adds it)."""
    store = _store()
    settings = load_settings()
    kb = store.get_kb(kb_id)
    if kb is None:
        return NoteResult(False, f"No knowledge base {kb_id!r}.")
    if not by_user and kb.agent_additions == "off":
        return NoteResult(False, f"{kb.name} doesn't take additions from agents.")
    title = " ".join(title.split())[:200]
    text = text.strip()
    if not title or not text:
        return NoteResult(False, "A note needs a title and some text.")
    if by_user and len(text.encode()) > note_limit_bytes(settings):
        return NoteResult(
            False, f"That's too long: notes are limited to {settings.max_file_mb} MB."
        )
    if not by_user and extract.tokens(text) > settings.max_addition_tokens:
        return NoteResult(
            False,
            f"That's too long: keep a note under about {settings.max_addition_tokens} tokens.",
        )
    if not by_user and session_id and store.session_additions(session_id) >= settings.max_additions:
        return NoteResult(
            False,
            f"This session has already added {settings.max_additions} notes, the most allowed.",
        )
    about_id = ""
    if about.strip():
        rid = parse_chunk_ref(about)
        ch = store.get_chunk(rid)
        d = store.get_document(ch.document_id if ch else rid)
        if d is None or d.kb_id != kb_id:
            return NoteResult(False, f"{about!r} isn't a document in {kb.name}.")
        about_id = d.id
    parsed = extract.extract("note.md", text.encode())
    sections = parsed.sections if parsed and parsed.sections else [extract.Section("", text)]
    doc = extract.Extracted(title, sections)
    chunks = make_chunks(title, doc, settings)
    # Near-copy check: refuse a note that repeats what's already there.
    vecs = store.vectors(kb_id)
    for ch in chunks:
        if ch.vector is None:
            continue
        for cid, (v, _d) in vecs.items():
            if models.dot(ch.vector, v) >= NEAR_COPY:
                return NoteResult(False, f"{kb.name} already says this: see [kb:{cid}].")
    src = store.agent_source(kb_id)
    state = "active" if by_user or kb.agent_additions == "use" else "held"
    path = f"notes/{time.strftime('%Y-%m-%d')}-{extract.slug_text(title)}"
    saved = store.save_document(
        kb_id,
        src.id,
        path,
        title=title,
        content_hash=hashlib.sha256(text.encode()).hexdigest(),
        chunks=chunks,
        modified_at=time.time(),
        state=state,
        author="you" if by_user else author,
        session_id=session_id,
        task_id=task_id,
        project_id=project_id,
        about=about_id,
        body=text,
    )
    store.log(
        kb_id,
        "note",
        f"{'You' if by_user else author or 'An agent'} added “{title}”"
        + (" (waiting for approval)" if state == "held" else ""),
        saved.id,
    )
    if state == "held":
        msg = (
            f"Added [kb:{saved.id}] to {kb.name}. It waits for the user's approval before "
            "other agents can find it."
        )
    else:
        msg = f"Added [kb:{saved.id}] to {kb.name}."
    return NoteResult(True, msg, saved)


def make_knowledge_tools(
    session_manager: Any, session_id: str, project_id: str | None, role: str | None
) -> list[Any]:
    workspace = project_id or ""
    hints.register(session_id, workspace, role)

    def _kbs() -> dict[str, str]:
        w = hints.who(session_id)
        return hints.visible(w.workspace or workspace, w.role or role)

    def _resolve(kb: str) -> tuple[list[str], str]:
        """kb ids to search for a name or id the agent gave ('' = all)."""
        visible = _kbs()
        if not kb.strip():
            return list(visible), ""
        store = _store()
        want = kb.strip().lower()
        for kid in visible:
            k = store.get_kb(kid)
            if kid == want or (k and k.name.lower() == want):
                return [kid], ""
        return [], f"No knowledge base {kb!r} here. Use list_kb to see which ones you can use."

    @_tool_dec(
        description=(
            "List the knowledge bases you can search: documents the user brought in (docs, notes, "
            "runbooks) for this workspace or role, with what each holds."
        )
    )
    def list_kb() -> str:
        """List the knowledge bases available to this session.

        Returns:
            One line per knowledge base: id, name, description, document count.
        """
        store = _store()
        visible = _kbs()
        if not visible:
            return "No knowledge bases are attached to this session."
        lines = []
        for kid, mode in visible.items():
            kb = store.get_kb(kid)
            if kb is None:
                continue
            n = store.counts(kid)["documents"]
            adds = {"off": "", "hold": ", takes notes (reviewed)", "use": ", takes notes"}[
                kb.agent_additions
            ]
            lines.append(
                f"- {kid}: {kb.name} ({n} documents{adds})"
                + (f": {kb.description}" if kb.description else "")
            )
        return "\n".join(lines) + "\n\nSearch with search_kb(query), open with read_kb(id)."

    @_tool_dec(
        description=(
            "Search the knowledge bases attached to this session (the user's docs and notes) by "
            "meaning and keywords. Returns chunk ids with where they sit and a one-line summary of "
            "each document; open one with read_kb."
        )
    )
    def search_kb(query: str, kb: str = "", limit: int = 5) -> str:
        """Search knowledge bases.

        Args:
            query: What you want to know, in plain words.
            kb: Optional: one knowledge base's id or name to search. Empty searches all.
            limit: How many results to return (at most 10).

        Returns:
            Matching chunks with ids, headings, document summaries and scores.
        """
        ids, err = _resolve(kb)
        if err:
            return err
        if not ids:
            return "No knowledge bases are attached to this session."
        result = search(_store(), query, ids, limit=max(1, min(10, limit)), cutoff=0.0)
        if not result.hits:
            return "Nothing matches." + (f" ({result.note})" if result.note else "")
        hints.mark_shown(session_id, [h.chunk.id for h in result.hits])
        _store().record_use([h.chunk.id for h in result.hits], session_id, "searched")
        lines = []
        for h in result.hits:
            where = h.chunk.heading or h.document.title
            summary = f"\n  {h.document.summary}" if h.document.summary else ""
            lines.append(f"- [{h.ref}] {where} ({h.kb_name}, score {h.relevance:.2f}){summary}")
        return "\n".join(lines) + "\n\nOpen one with read_kb(id)."

    @_tool_dec(
        description=(
            "Open a knowledge base chunk by its id (such as kb:stripe-docs#41) to read it with the "
            "chunks around it, and where the document came from."
        )
    )
    def read_kb(id: str, around: int = 1) -> str:  # noqa: A002 - the name agents see
        """Read a knowledge base chunk in context.

        Args:
            id: The chunk id, such as kb:stripe-docs#41.
            around: How many chunks before and after to include (0 to 3).

        Returns:
            The document's title, source and summary, then the chunks.
        """
        store = _store()
        rid = parse_chunk_ref(id)
        ch = store.get_chunk(rid)
        doc = store.get_document(ch.document_id if ch else rid)
        if doc is not None and doc.kb_id not in _kbs():
            return f"{id} is in a knowledge base this session can't use."
        text, shown = read_text(id, around)
        if shown:
            store.record_use(shown[:1] if ch is None else [ch.id], session_id, "opened")
            hints.mark_shown(session_id, shown)
        return text

    @_tool_dec(
        description=(
            "Add a reference note to a knowledge base: material another agent would want to read "
            "in full, such as an API's undocumented limits, how a subsystem works, or notes from "
            "researching a library. For short lessons or preferences use remember instead. You "
            "can't change the user's documents; to correct one, pass its id as about. Notes may "
            "wait for the user's approval before others can find them. Never include secrets."
        )
    )
    def add_to_kb(kb: str, title: str, text: str, about: str = "") -> str:
        """Add a note to a knowledge base.

        Args:
            kb: The knowledge base's id or name (see list_kb).
            title: A clear title for the note.
            text: The note, in Markdown. Name things and use real dates so it reads well later.
            about: Optional: the id of a document or chunk this extends or corrects.

        Returns:
            Whether it was added, and whether it waits for approval.
        """
        ids, err = _resolve(kb)
        if err or not ids or not kb.strip():
            return err or "Say which knowledge base: see list_kb."
        s = session_manager.get(session_id) if session_manager is not None else None
        name = getattr(s, "name", "") or "agent"
        task_id = getattr(s, "task_id", "") or ""
        result = add_note(
            ids[0],
            title,
            text,
            about=about,
            author=f"agent:{name}",
            session_id=session_id,
            task_id=task_id,
            project_id=workspace,
        )
        return result.message

    return [list_kb, search_kb, read_kb, add_to_kb]
