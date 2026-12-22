"""Where documents come from: a folder on this machine, a path in a
workspace's repo, web pages, uploaded files, or agents' notes.

Each source lists its documents as Items: a path (stable within the
source), a version that changes when the document does (so unchanged ones
are skipped without reading them), and a way to read the bytes.
"""

from __future__ import annotations

import fnmatch
import hashlib
import ipaddress
import os
import socket
import stat
import subprocess
import time
import urllib.robotparser
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urldefrag, urljoin, urlparse

import httpx

from agent_knots.knowledge.extract import SUPPORTED, html_links, kind_for
from agent_knots.knowledge.store import Source

# Never worth indexing. Build output folders (build, dist, target...) are
# not listed: a notes folder can have a real "build" section, and in a
# code checkout the folder's own .gitignore already leaves them out.
DEFAULT_IGNORE = [
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".next",
    ".cache",
    ".idea",
    ".vscode",
    "*.lock",
    "package-lock.json",
    "*.min.js",
    "*.min.css",
    "*.map",
    ".DS_Store",
]
USER_AGENT = "agent-knots knowledge indexer"
# Tests swap in an httpx.MockTransport; None means real network.
_transport: httpx.BaseTransport | None = None
TIMEOUT = 20.0
MAX_ROBOTS_BYTES = 512 * 1024
MAX_CRAWL_BYTES = 64 * 1024 * 1024
MAX_CRAWL_REQUESTS = 250
MAX_CRAWL_SECONDS = 120.0


class SourceError(RuntimeError):
    """The source can't be read at all (missing folder, unknown workspace)."""


class CrawlLimitError(SourceError):
    """A crawl reached its request, time or total-content budget."""


@dataclass
class _CrawlBudget:
    requests_left: int
    deadline: float
    bytes_read: int = 0

    def check_time(self) -> None:
        if time.monotonic() >= self.deadline:
            raise CrawlLimitError("Web crawl exceeded its time limit")

    def request(self) -> None:
        self.check_time()
        if self.requests_left <= 0:
            raise CrawlLimitError("Web crawl exceeded its request limit")
        self.requests_left -= 1

    def consume(self, size: int) -> None:
        self.check_time()
        if self.bytes_read + size > MAX_CRAWL_BYTES:
            raise CrawlLimitError("Web crawl exceeded its total-content limit")
        self.bytes_read += size

    def timeout(self) -> float:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise CrawlLimitError("Web crawl exceeded its time limit")
        return min(TIMEOUT, remaining)


@dataclass
class Item:
    path: str
    version: str
    read: Callable[[], tuple[bytes, str]]  # (bytes, content type)
    modified: float | None = None


def uploads_dir(kb_id: str) -> Path:
    from agent_knots.config import home_dir

    d = home_dir() / "knowledge" / "uploads" / kb_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def _ignored(rel: str, patterns: list[str]) -> bool:
    parts = rel.split("/")
    for pat in patterns:
        pat = pat.strip().rstrip("/")
        if not pat or pat.startswith("#"):
            continue
        if "/" in pat:
            if fnmatch.fnmatch(rel, pat.lstrip("/")) or fnmatch.fnmatch(
                rel, pat.lstrip("/") + "/*"
            ):
                return True
        elif any(fnmatch.fnmatch(p, pat) for p in parts):
            return True
    return False


def ignore_patterns(src: Source, root: Path | None = None) -> list[str]:
    pats = list(DEFAULT_IGNORE)
    extra = src.options.get("ignore") or []
    if isinstance(extra, str):
        extra = extra.splitlines()
    pats += [str(p) for p in extra]
    if root is not None:
        for name in (".gitignore", ".kbignore"):
            f = root / name
            if f.is_file():
                try:
                    lines = f.read_text(errors="replace").splitlines()
                except OSError:
                    continue
                # Negations ("!keep.md") aren't supported: skip them rather
                # than read them as "ignore a file called !keep.md".
                pats += [ln for ln in lines if not ln.strip().startswith("!")]
    return pats


def list_items(src: Source, max_bytes: int, max_pages: int = 200) -> tuple[list[Item], dict]:
    """The source's documents now, and the state to remember for next time."""
    if src.kind == "folder":
        return _folder(Path(os.path.expanduser(src.location)), src, max_bytes), {}
    if src.kind == "upload":
        return _folder(uploads_dir(src.kb_id), src, max_bytes, ignore=False), {}
    if src.kind == "repo_path":
        return _repo(src, max_bytes)
    if src.kind == "url":
        return _crawl(src, max_bytes, max_pages)
    return [], {}


# ── folders and uploads ────────────────────────────────────────────────


def _folder(root: Path, src: Source, max_bytes: int, ignore: bool = True) -> list[Item]:
    if not root.is_dir():
        raise SourceError(f"Folder not found: {root}")
    root = root.resolve()
    pats = ignore_patterns(src, root) if ignore else []
    items: list[Item] = []
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = os.path.relpath(dirpath, root)
        rel_dir = "" if rel_dir == "." else rel_dir.replace(os.sep, "/")
        dirnames[:] = sorted(
            d for d in dirnames
            if not _ignored(f"{rel_dir}/{d}".lstrip("/"), pats)
            and _folder_path_is_safe(root, Path(dirpath) / d)
        )
        for name in sorted(filenames):
            rel = f"{rel_dir}/{name}".lstrip("/")
            if pats and _ignored(rel, pats):
                continue
            if not kind_for(name):
                continue
            full = Path(dirpath) / name
            try:
                if not _folder_path_is_safe(root, full):
                    continue
                st = full.lstat()
                if not stat.S_ISREG(st.st_mode):
                    continue
            except OSError:
                continue
            if st.st_size > max_bytes or st.st_size == 0:
                continue
            items.append(
                Item(
                    path=rel,
                    version=f"{st.st_mtime_ns}:{st.st_size}",
                    modified=st.st_mtime,
                    read=lambda f=full, r=root: (_read_folder_file(r, f, max_bytes), ""),
                )
            )
    return items


def _folder_path_is_safe(root: Path, path: Path) -> bool:
    try:
        if path.is_symlink():
            return False
        resolved = path.resolve(strict=True)
        return resolved != root and resolved.is_relative_to(root)
    except (OSError, RuntimeError):
        return False


def _read_folder_file(root: Path, path: Path, max_bytes: int) -> bytes:
    if not _folder_path_is_safe(root, path):
        raise OSError(f"File is outside the source folder: {path}")
    relative = path.relative_to(root)
    directory_flags = (
        os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    )
    root_fd = os.open(root, directory_flags)
    parent_fd = root_fd
    fd = -1
    try:
        for part in relative.parts[:-1]:
            next_fd = os.open(part, directory_flags, dir_fd=parent_fd)
            if parent_fd != root_fd:
                os.close(parent_fd)
            parent_fd = next_fd
        fd = os.open(
            relative.parts[-1],
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=parent_fd,
        )
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"Not a regular file: {path}")
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            data = fh.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise OSError(f"File exceeds the {max_bytes}-byte limit: {path}")
        return data
    finally:
        if fd >= 0:
            os.close(fd)
        if parent_fd != root_fd:
            os.close(parent_fd)
        os.close(root_fd)


# ── a path in a workspace repo ─────────────────────────────────────────


def _git(repo: str, *args: str, binary: bool = False) -> bytes | str:
    out = subprocess.run(["git", "-C", repo, *args], capture_output=True, timeout=60, check=False)
    if out.returncode != 0:
        raise SourceError(out.stderr.decode(errors="replace").strip()[:300] or "git failed")
    return out.stdout if binary else out.stdout.decode(errors="replace")


def _repo(src: Source, max_bytes: int) -> tuple[list[Item], dict]:
    """Files under a path of a workspace's repo, as committed on its
    default branch (not whatever is checked out or half-edited)."""
    from agent_knots.storage import project_store

    ws = str(src.options.get("workspace") or "")
    project = project_store().get(ws) if ws else None
    if project is None:
        raise SourceError("The workspace for this source no longer exists")
    repo = project.repository
    if not repo or not Path(repo).exists():
        raise SourceError(f"The workspace's repository isn't on this machine: {repo}")
    branch = str(src.options.get("branch") or project.default_branch or "HEAD")
    sub = src.location.strip().strip("/")
    commit = str(_git(repo, "rev-parse", branch)).strip()
    listing = str(_git(repo, "ls-tree", "-r", "-l", commit, "--", sub or "."))
    pats = ignore_patterns(src)
    items: list[Item] = []
    for line in listing.splitlines():
        meta, _, path = line.partition("\t")
        fields = meta.split()
        if len(fields) < 4 or fields[1] != "blob":
            continue
        sha, size = fields[2], fields[3]
        if _ignored(path, pats) or not kind_for(path):
            continue
        if size.isdigit() and (int(size) > max_bytes or int(size) == 0):
            continue
        items.append(
            Item(
                path=path,
                version=sha,
                read=lambda s=sha: (_git(repo, "cat-file", "blob", s, binary=True), ""),
            )
        )
    return items, {"commit": commit, "branch": branch}


# ── web pages ──────────────────────────────────────────────────────────


def _norm(url: str) -> str:
    url, _ = urldefrag(url)
    return url


MAX_REDIRECTS = 5


def _client() -> httpx.Client:
    # Redirects are followed by _get, so each hop's host is checked.
    return httpx.Client(
        timeout=TIMEOUT,
        follow_redirects=False,
        transport=_transport,
        headers={"User-Agent": USER_AGENT},
    )


def _addresses(host: str) -> list[str]:
    """The host's IP addresses. Tests swap this out."""
    return [str(info[4][0]) for info in socket.getaddrinfo(host, None)]


def check_host(url: str, allow_private: bool) -> None:
    """Refuse a URL whose host is this machine, a link-local address (cloud
    metadata) or a private network, unless the source allows private
    addresses: a crawled page becomes text agents read, so a source must
    not be able to pull internal pages in by accident or by redirect.

    Known, accepted gap: httpx resolves the host again to connect, so a
    DNS-rebinding name (public when checked, private when fetched) could
    still get through. Closing it means pinning the checked IP into the
    transport, which isn't worth it for a cockpit that runs locally."""
    host = urlparse(url).hostname or ""
    if not host:
        raise SourceError(f"No host in {url}")
    if allow_private:
        return
    try:
        addrs = _addresses(host)
    except OSError:
        # Not resolvable here: behind a proxy only the proxy can resolve it,
        # and otherwise the request fails on its own. Nothing local to refuse.
        addrs = []
    for a in addrs:
        ip = ipaddress.ip_address(a.split("%", 1)[0])
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            raise SourceError(
                f"{host} is a private or local address ({a}). Turn on "
                '"allow private addresses" for this source to index an internal site.'
            )


def _get(
    client: httpx.Client, url: str, allow_private: bool, max_bytes: int,
    budget: _CrawlBudget, headers: dict[str, str] | None = None,
) -> httpx.Response:
    request: httpx.Request | None = None
    for _ in range(MAX_REDIRECTS + 1):
        budget.request()
        check_host(url, allow_private)
        with client.stream("GET", url, headers=headers or {}, timeout=budget.timeout()) as streamed:
            request = streamed.request
            if (streamed.status_code in (301, 302, 303, 307, 308)
                    and "location" in streamed.headers):
                url = urljoin(str(streamed.url), streamed.headers["location"])
                continue
            length = streamed.headers.get("content-length")
            if length:
                try:
                    declared = int(length)
                except ValueError:
                    declared = 0
                if declared > max_bytes:
                    raise SourceError(f"Web response exceeds the {max_bytes}-byte limit")
            body = bytearray()
            for chunk in streamed.iter_bytes(chunk_size=64 * 1024):
                if len(body) + len(chunk) > max_bytes:
                    raise SourceError(f"Web response exceeds the {max_bytes}-byte limit")
                budget.consume(len(chunk))
                body.extend(chunk)
            return httpx.Response(
                streamed.status_code, headers=streamed.headers, content=bytes(body), request=request
            )
    assert request is not None
    raise httpx.TooManyRedirects("too many redirects", request=request)


def _robots(
    client: httpx.Client, start: str, allow_private: bool, budget: _CrawlBudget
) -> urllib.robotparser.RobotFileParser | None:
    u = urlparse(start)
    rp = urllib.robotparser.RobotFileParser()
    try:
        r = _get(client, f"{u.scheme}://{u.netloc}/robots.txt", allow_private,
                  MAX_ROBOTS_BYTES, budget)
    except CrawlLimitError:
        raise
    except (httpx.HTTPError, SourceError):
        return None
    if r.status_code != 200:
        return None
    rp.parse(r.text.splitlines())
    return rp


def _crawl(src: Source, max_bytes: int, max_pages: int) -> tuple[list[Item], dict]:
    """Pages from a start URL, following links under a prefix to a depth.
    Each page is fetched once here (to find links), so its bytes are kept
    for indexing; ETags and Last-Modified skip unchanged pages next time."""
    start = _norm(src.location.strip())
    if not start.startswith(("http://", "https://")):
        raise SourceError("A web source needs an http:// or https:// address")
    depth = int(src.options.get("depth", 1) or 0)
    prefix = str(src.options.get("prefix") or start.rsplit("/", 1)[0] + "/")
    limit = min(max_pages, int(src.options.get("max_pages") or max_pages))
    allow_private = bool(src.options.get("allow_private"))
    check_host(start, allow_private)  # a refused start URL fails the source
    budget = _CrawlBudget(MAX_CRAWL_REQUESTS, time.monotonic() + MAX_CRAWL_SECONDS)
    old_pages = src.state.get("pages", {}) if isinstance(src.state.get("pages"), dict) else {}
    pages: dict[str, dict[str, str]] = {}
    items: list[Item] = []
    seen = {start}
    queue: deque[tuple[str, int]] = deque([(start, 0)])
    with _client() as client:
        robots = _robots(client, start, allow_private, budget)
        while queue and len(items) < limit:
            url, d = queue.popleft()
            if robots is not None and not robots.can_fetch(USER_AGENT, url):
                continue
            prev = old_pages.get(url, {})
            headers = {}
            if prev.get("etag"):
                headers["If-None-Match"] = prev["etag"]
            if prev.get("modified"):
                headers["If-Modified-Since"] = prev["modified"]
            try:
                r = _get(client, url, allow_private, max_bytes, budget, headers)
            except CrawlLimitError:
                raise
            except (httpx.HTTPError, SourceError):
                continue
            if r.status_code == 304:
                # Unchanged: keep its old version so it's skipped, but we
                # can't follow its links without the body. Its known
                # children were remembered last time.
                pages[url] = prev
                items.append(Item(path=url, version=prev.get("version", ""), read=_gone))
                for child in prev.get("links", "").split("\n"):
                    if child and child not in seen and d < depth:
                        seen.add(child)
                        queue.append((child, d + 1))
                continue
            if r.status_code != 200:
                continue
            ctype = r.headers.get("content-type", "")
            final = _norm(str(r.url))
            if not kind_for(final, ctype):
                continue
            body = r.content
            version = r.headers.get("etag") or hashlib.sha256(body).hexdigest()[:16]
            links: list[str] = []
            if kind_for(final, ctype) == "html" and d < depth:
                for href in html_links(r.text):
                    child = _norm(urljoin(final, href))
                    if child.startswith(prefix) and child not in seen and _web_ok(child):
                        seen.add(child)
                        links.append(child)
                        queue.append((child, d + 1))
            pages[url] = {
                "etag": r.headers.get("etag", ""),
                "modified": r.headers.get("last-modified", ""),
                "version": version,
                "links": "\n".join(links[:500]),
            }
            items.append(
                Item(
                    path=url,
                    version=version,
                    read=lambda b=body, c=ctype: (b, c),
                    modified=time.time(),
                )
            )
    return items, {"pages": pages}


def _gone() -> tuple[bytes, str]:
    raise SourceError("unchanged")


def _web_ok(url: str) -> bool:
    path = urlparse(url).path.lower()
    ext = os.path.splitext(path)[1]
    return not ext or ext in SUPPORTED or ext in (".php", ".asp", ".aspx", ".jsp")


def iter_upload_names(kb_id: str) -> Iterator[str]:
    d = uploads_dir(kb_id)
    for p in sorted(d.iterdir()):
        if p.is_file():
            yield p.name


def safe_upload_name(name: str) -> str:
    base = os.path.basename(name.replace("\\", "/")).strip() or "upload"
    base = "".join(c if c.isalnum() or c in "-_. " else "_" for c in base)[:120]
    return base.lstrip(".") or "upload"
