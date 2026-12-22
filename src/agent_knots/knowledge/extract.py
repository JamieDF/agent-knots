"""Text out of files and pages, keeping the heading structure, so a chunk
knows where in a document it sits ("Webhooks › Verifying signatures").

extract() returns the document's title and its sections: (heading path,
text) pairs in reading order. chunk() packs sections into chunks of about
the configured size.
"""

from __future__ import annotations

import io
import logging
import math
import multiprocessing
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import PurePosixPath
from typing import Any

TEXT_EXTS = {".txt", ".text", ".rst", ".adoc", ".org", ".csv", ".log"}
MD_EXTS = {".md", ".markdown", ".mdx"}
HTML_EXTS = {".html", ".htm", ".xhtml"}
PDF_EXTS = {".pdf"}
MAX_HTML_LINKS = 500
MAX_PDF_PAGES = 100
MAX_PDF_TEXT_CHARS = 250_000
PDF_TIMEOUT_SECONDS = 10.0
logger = logging.getLogger(__name__)
CODE_EXTS = {
    ".py",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".go",
    ".rs",
    ".java",
    ".kt",
    ".rb",
    ".php",
    ".c",
    ".h",
    ".cc",
    ".cpp",
    ".hpp",
    ".cs",
    ".swift",
    ".scala",
    ".sh",
    ".bash",
    ".zsh",
    ".sql",
    ".lua",
    ".ex",
    ".exs",
    ".clj",
    ".hs",
    ".ml",
    ".r",
    ".jl",
    ".dart",
    ".vue",
    ".svelte",
    ".toml",
    ".yaml",
    ".yml",
    ".json",
    ".ini",
    ".cfg",
    ".proto",
    ".graphql",
    ".tf",
}
SUPPORTED = TEXT_EXTS | MD_EXTS | HTML_EXTS | PDF_EXTS | CODE_EXTS
SEP = " › "


@dataclass
class Section:
    heading: str
    text: str


@dataclass
class Extracted:
    title: str
    sections: list[Section]

    @property
    def text(self) -> str:
        return "\n\n".join(s.text for s in self.sections)


def tokens(text: str) -> int:
    """A rough token count: about four characters a token."""
    return math.ceil(len(text) / 4)


def kind_for(path: str, content_type: str = "") -> str:
    """'markdown', 'html', 'pdf', 'code', 'text', or '' (not supported)."""
    ct = content_type.split(";")[0].strip().lower()
    if ct == "text/html" or ct == "application/xhtml+xml":
        return "html"
    if ct == "application/pdf":
        return "pdf"
    if ct in ("text/markdown", "text/x-markdown"):
        return "markdown"
    ext = PurePosixPath(path.split("?")[0]).suffix.lower()
    if ext in MD_EXTS:
        return "markdown"
    if ext in HTML_EXTS:
        return "html"
    if ext in PDF_EXTS:
        return "pdf"
    if ext in CODE_EXTS:
        return "code"
    if ext in TEXT_EXTS or (ct.startswith("text/") and ct):
        return "text"
    name = PurePosixPath(path).name.lower()
    if name in ("readme", "license", "changelog", "makefile", "dockerfile"):
        return "text"
    return ""


def slug_text(text: str, n: int = 50) -> str:
    out = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return out[:n].strip("-") or "note"


def _stem(path: str) -> str:
    return PurePosixPath(path.rstrip("/").split("?")[0]).stem or path


def extract(path: str, data: bytes, content_type: str = "") -> Extracted | None:
    kind = kind_for(path, content_type)
    if not kind:
        return None
    if kind == "pdf":
        return _pdf(path, data)
    text = _decode(data)
    if text is None:
        return None
    if kind == "markdown":
        return _markdown(path, text)
    if kind == "html":
        return _html(path, text)
    if kind == "code":
        return _code(path, text)
    return Extracted(_stem(path), [Section("", text.strip())] if text.strip() else [])


def _decode(data: bytes) -> str | None:
    if b"\x00" in data[:4096]:
        return None
    for enc in ("utf-8", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return None


# ── markdown ───────────────────────────────────────────────────────────

_FRONT = re.compile(r"\A---\n.*?\n---\n", re.S)
_HEAD = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")


def _markdown(path: str, text: str) -> Extracted:
    front_title = ""
    m = _FRONT.match(text)
    if m:
        t = re.search(r"^title:\s*['\"]?(.*?)['\"]?\s*$", m.group(0), re.M)
        front_title = t.group(1).strip() if t else ""
        text = text[m.end() :]
    stack: list[tuple[int, str]] = []
    sections: list[Section] = []
    buf: list[str] = []
    title = front_title
    in_fence = False

    def flush() -> None:
        body = "\n".join(buf).strip()
        buf.clear()
        if body:
            sections.append(Section(SEP.join(h for _, h in stack), body))

    for line in text.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
            buf.append(line)
            continue
        hm = None if in_fence else _HEAD.match(line)
        if hm:
            flush()
            level, name = len(hm.group(1)), hm.group(2).strip()
            if level == 1 and not title:
                title = name
                stack = []
                continue
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, name))
            continue
        buf.append(line)
    flush()
    return Extracted(title or _stem(path), sections)


# ── html ───────────────────────────────────────────────────────────────


class _HTMLText(HTMLParser):
    SKIP = {
        "script",
        "style",
        "nav",
        "footer",
        "noscript",
        "svg",
        "template",
        "aside",
        "form",
        "button",
        "select",
    }
    BLOCK = {
        "p",
        "div",
        "li",
        "tr",
        "br",
        "pre",
        "blockquote",
        "section",
        "article",
        "table",
        "ul",
        "ol",
        "dd",
        "dt",
        "figcaption",
        "main",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.links: list[str] = []
        self.sections: list[Section] = []
        self._stack: list[tuple[int, str]] = []
        self._buf: list[str] = []
        self._skip = 0
        self._heading: int | None = None
        self._htext: list[str] = []
        self._in_title = False
        self._in_pre = 0
        self.h1 = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            href = dict(attrs).get("href")
            if href and len(self.links) < MAX_HTML_LINKS:
                self.links.append(href)
        if tag in self.SKIP:
            self._skip += 1
            return
        if tag == "title":
            self._in_title = True
        if tag == "pre":
            self._in_pre += 1
        if re.fullmatch(r"h[1-6]", tag) and not self._skip:
            self._flush()
            self._heading = int(tag[1])
            self._htext = []
        elif tag in self.BLOCK:
            self._buf.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP:
            self._skip = max(0, self._skip - 1)
            return
        if tag == "title":
            self._in_title = False
        if tag == "pre":
            self._in_pre = max(0, self._in_pre - 1)
        if re.fullmatch(r"h[1-6]", tag) and self._heading is not None:
            level, name = self._heading, " ".join("".join(self._htext).split())
            self._heading = None
            if not name:
                return
            if level == 1 and not self.h1:
                self.h1 = name
                self._stack = []
                return
            while self._stack and self._stack[-1][0] >= level:
                self._stack.pop()
            self._stack.append((level, name))
        elif tag in self.BLOCK:
            self._buf.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
            return
        if self._skip:
            return
        if self._heading is not None:
            self._htext.append(data)
            return
        self._buf.append(data if self._in_pre else re.sub(r"[ \t\r\f\v]+", " ", data))

    def _flush(self) -> None:
        raw = "".join(self._buf)
        self._buf = []
        lines = [ln.rstrip() for ln in raw.split("\n")]
        text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
        if text:
            self.sections.append(Section(SEP.join(h for _, h in self._stack), text))

    def close(self) -> None:
        super().close()
        self._flush()


def html_links(text: str) -> list[str]:
    p = _HTMLText()
    p.feed(text)
    p.close()
    return p.links


def _html(path: str, text: str) -> Extracted:
    p = _HTMLText()
    p.feed(text)
    p.close()
    title = p.h1 or " ".join(p.title.split()) or _stem(path)
    return Extracted(title, p.sections)


# ── pdf ────────────────────────────────────────────────────────────────


def _parse_pdf(data: bytes, max_pages: int, max_chars: int) -> tuple[str, list[tuple[str, str]]]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    try:
        title = str((reader.metadata or {}).get("/Title") or "").strip()[:200]
    except Exception:
        title = ""
    sections: list[tuple[str, str]] = []
    remaining = max_chars
    for i, page in enumerate(reader.pages, 1):
        if i > max_pages or remaining <= 0:
            break
        text = (page.extract_text() or "").strip()
        if text:
            text = text[:remaining]
            remaining -= len(text)
            sections.append((f"Page {i}", text))
    return title, sections


def _pdf_worker(connection: Any, data: bytes) -> None:
    try:
        connection.send((_parse_pdf(data, MAX_PDF_PAGES, MAX_PDF_TEXT_CHARS), ""))
    except Exception as exc:
        connection.send((None, type(exc).__name__))
    finally:
        connection.close()


def _stop_pdf_worker(process: multiprocessing.Process) -> None:
    if process.is_alive():
        process.terminate()
        process.join(1)
    if process.is_alive():
        process.kill()
        process.join()


def _pdf(path: str, data: bytes) -> Extracted | None:
    try:
        import pypdf  # noqa: F401
    except ImportError:  # pragma: no cover - pypdf is a dependency
        return None
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(target=_pdf_worker, args=(sender, data), daemon=True)
    started = False
    try:
        process.start()
        started = True
        sender.close()
        if not receiver.poll(PDF_TIMEOUT_SECONDS):
            _stop_pdf_worker(process)
            logger.warning("PDF extraction timed out for %s", path)
            return None
        try:
            result, error = receiver.recv()
        except EOFError:
            result, error = None, "worker exited without a result"
        process.join(1)
        if process.is_alive():
            _stop_pdf_worker(process)
            result = None
        if process.exitcode != 0:
            logger.warning("PDF extraction failed for %s: worker exited with %s",
                           path, process.exitcode)
            return None
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("Could not start PDF extraction for %s: %s", path, type(exc).__name__)
        return None
    finally:
        receiver.close()
        sender.close()
        if started:
            _stop_pdf_worker(process)
            process.close()
    if result is None:
        logger.warning("PDF extraction failed for %s: %s", path, error)
        return None
    title, raw_sections = result
    sections = [Section(heading, text) for heading, text in raw_sections]
    if _placeholder_title(title):
        # Many PDF writers stamp "untitled" or the source file name into
        # the metadata. The first short line of the text is a better name.
        first = next((ln.strip() for s in sections for ln in s.text.splitlines() if ln.strip()), "")
        title = first if 0 < len(first) <= 80 else ""
    return Extracted(title or _stem(path), sections)


def _placeholder_title(title: str) -> bool:
    t = title.strip().lower()
    return (
        not t
        or t in ("untitled", "untitled document", "document", "title", "none")
        or t.startswith("microsoft word - ")
        or bool(re.search(r"\.(docx?|pdf|odt|pages|rtf|txt)$", t))
    )


# ── code ───────────────────────────────────────────────────────────────

_DEF = re.compile(
    r"^(?:export\s+)?(?:async\s+)?(?:def|class|function|func|fn|pub\s+fn|impl|struct|interface|type|"
    r"public\s+class|private\s+class|module)\s+([A-Za-z_][\w]*)"
)


def _code(path: str, text: str) -> Extracted:
    """Split at top-level definitions where the line starts one; the
    chunker then packs small ones together."""
    sections: list[Section] = []
    buf: list[str] = []
    name = ""
    for line in text.splitlines():
        m = _DEF.match(line)
        if m and buf and any(b.strip() for b in buf):
            sections.append(Section(name, "\n".join(buf).strip("\n")))
            buf = []
        if m:
            name = m.group(1)
        buf.append(line)
    if any(b.strip() for b in buf):
        sections.append(Section(name, "\n".join(buf).strip("\n")))
    return Extracted(PurePosixPath(path).name, sections)


# ── chunking ───────────────────────────────────────────────────────────


@dataclass
class Piece:
    heading: str
    text: str
    tokens: int


def _split_long(text: str, size: int) -> list[str]:
    """Break a paragraph over size tokens at sentence ends, then lines,
    then hard."""
    if tokens(text) <= size:
        return [text]
    parts = re.split(r"(?<=[.!?])\s+|\n", text)
    out, cur = [], ""
    for p in parts:
        if not p:
            continue
        cand = f"{cur} {p}".strip() if cur else p
        if tokens(cand) <= size:
            cur = cand
            continue
        if cur:
            out.append(cur)
        while tokens(p) > size:
            out.append(p[: size * 4])
            p = p[size * 4 :]
        cur = p
    if cur:
        out.append(cur)
    return out


def chunk(doc: Extracted, size: int = 400, overlap: int = 50) -> list[Piece]:
    """Pack sections into chunks of about size tokens. A chunk never spans
    two headings unless the sections are small; then the later headings go
    inline so the text still reads right. Consecutive chunks of one long
    section overlap by about overlap tokens."""
    pieces: list[Piece] = []
    cur_head, cur, cur_tok = "", [], 0

    def emit() -> None:
        nonlocal cur, cur_tok
        text = "\n\n".join(cur).strip()
        if text:
            pieces.append(Piece(cur_head, text, tokens(text)))
        cur, cur_tok = [], 0

    for sec in doc.sections:
        paras = [p.strip() for p in re.split(r"\n\s*\n", sec.text) if p.strip()]
        sec_tok = tokens(sec.text)
        # A new heading starts a new chunk, unless what's open is small
        # and this section fits beside it.
        if cur and sec.heading != cur_head:
            if cur_tok < size // 3 and cur_tok + sec_tok <= size:
                leaf = sec.heading.split(SEP)[-1] if sec.heading else ""
                if leaf:
                    cur.append(f"[{leaf}]")
            else:
                emit()
        if not cur:
            cur_head = sec.heading
        for para in paras:
            for part in _split_long(para, size):
                t = tokens(part)
                if cur and cur_tok + t > size:
                    tail = cur[-1] if overlap and tokens(cur[-1]) <= overlap else ""
                    emit()
                    cur_head = sec.heading
                    if tail:
                        cur, cur_tok = [tail], tokens(tail)
                cur.append(part)
                cur_tok += t
    emit()
    return pieces


def embed_text(title: str, piece: Piece) -> str:
    """What gets embedded and reranked: the chunk with where it sits."""
    where = SEP.join(p for p in (title, piece.heading) if p)
    return f"{where}\n{piece.text}" if where else piece.text
