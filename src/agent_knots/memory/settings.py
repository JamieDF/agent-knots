"""Settings → Memory: the model endpoints, schedules, approval and hint
settings. One config blob in state.db (KEY_MEMORY)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from agent_knots.storage.blobs import KEY_MEMORY, get_blob, set_blob

EMBED_APIS = ("tei", "openai")
RERANK_APIS = ("tei", "cohere")
APPROVAL_SOURCES = ("curator", "remember", "task_summary")
APPROVAL_CHOICES = ("use", "hold")


@dataclass
class Endpoint:
    """One model endpoint. api picks the request shape: "tei" for
    text-embeddings-inference, "openai" for /v1/embeddings, "cohere" for
    /v1/rerank. An empty url means the job is off; private destinations
    require explicit permission."""
    api: str = "tei"
    url: str = ""
    api_key: str = ""
    model: str = ""
    allow_private: bool = False

    @property
    def configured(self) -> bool:
        return bool(self.url.strip())


@dataclass
class HintSettings:
    limit: int = 5
    # The lowest relevance (0 to 1) a memory needs to become a hint. With
    # embeddings this is close to cosine similarity, so it depends on the
    # model; 0.6 suits bge-small.
    cutoff: float = 0.6
    # The same, for reranker scores, used whenever a reranker is set.
    # Cross-encoders such as ms-marco MiniLM give a relevant memory a
    # fraction of what they give a passage that answers a question, so
    # this sits far lower: against real sessions, relevant memories
    # scored 0.01 to 0.8 and unrelated ones under 0.003.
    rerank_cutoff: float = 0.01
    # Put the top memory's full text in the prompt when it scores this
    # high, instead of a one-line hint.
    inline_strong: bool = False
    inline_above: float = 0.85


@dataclass
class CuratorSettings:
    enabled: bool = True
    # A saved provider's name from Settings → Models; "" = the main default.
    provider: str = ""
    every_hours: float = 2.0


@dataclass
class UpkeepSettings:
    tidy_enabled: bool = True
    tidy_hour: int = 3
    review_enabled: bool = True
    review_weekday: int = 0  # Monday
    review_hour: int = 9


@dataclass
class MemorySettings:
    enabled: bool = True
    embeddings: Endpoint = field(default_factory=Endpoint)
    reranker: Endpoint = field(default_factory=Endpoint)
    # Each reranker candidate is cut to about this many tokens to fit the
    # model's window.
    rerank_cap_tokens: int = 240
    curator: CuratorSettings = field(default_factory=CuratorSettings)
    # Source -> "use" (in use straight away) or "hold" (until approved).
    approval: dict[str, str] = field(default_factory=lambda: dict.fromkeys(APPROVAL_SOURCES, "use"))
    hints: HintSettings = field(default_factory=HintSettings)
    upkeep: UpkeepSettings = field(default_factory=UpkeepSettings)

    def starts_held(self, source: str) -> bool:
        return self.approval.get(source, "use") == "hold"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _endpoint(d: Any, apis: tuple[str, ...]) -> Endpoint:
    if not isinstance(d, dict):
        return Endpoint(api=apis[0])
    api = str(d.get("api", apis[0]))
    return Endpoint(api=api if api in apis else apis[0], url=str(d.get("url", "")),
                    api_key=str(d.get("api_key", "")), model=str(d.get("model", "")),
                    allow_private=d.get("allow_private") is True)


def _sub(cls: type, d: Any) -> Any:
    base = cls()
    if not isinstance(d, dict):
        return base
    for k, default in asdict(base).items():
        v = d.get(k, default)
        try:
            setattr(base, k, type(default)(v))
        except (TypeError, ValueError):
            pass
    return base


def from_dict(d: Any) -> MemorySettings:
    s = MemorySettings()
    if not isinstance(d, dict):
        return s
    s.enabled = bool(d.get("enabled", True))
    s.embeddings = _endpoint(d.get("embeddings"), EMBED_APIS)
    s.reranker = _endpoint(d.get("reranker"), RERANK_APIS)
    try:
        s.rerank_cap_tokens = max(32, int(d.get("rerank_cap_tokens", 240)))
    except (TypeError, ValueError):
        pass
    s.curator = _sub(CuratorSettings, d.get("curator"))
    s.hints = _sub(HintSettings, d.get("hints"))
    s.upkeep = _sub(UpkeepSettings, d.get("upkeep"))
    approval = d.get("approval")
    if isinstance(approval, dict):
        for src in APPROVAL_SOURCES:
            if approval.get(src) in APPROVAL_CHOICES:
                s.approval[src] = approval[src]
    s.hints.limit = max(0, min(20, s.hints.limit))
    s.hints.cutoff = max(0.0, min(1.0, s.hints.cutoff))
    s.hints.rerank_cutoff = max(0.0, min(1.0, s.hints.rerank_cutoff))
    s.curator.every_hours = max(0.25, s.curator.every_hours)
    return s


def load() -> MemorySettings:
    return from_dict(get_blob(KEY_MEMORY))


def save(settings: MemorySettings) -> None:
    set_blob(KEY_MEMORY, settings.to_dict())
