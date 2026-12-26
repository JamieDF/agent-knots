"""Settings → Runs: how much an agent run sends to its model, and how long
its commands may take. One config blob in state.db (KEY_RUNS).

The defaults follow the HarnessTax study (arXiv 2612.05657, Dec 2026),
which ran the same models through different agent harnesses and found
that the harness barely changes success but changes cost up to 5x:

- Tool output capped at about 2K tokens, start and end kept, cut cost
  14 to 26% with no loss. ``tool_output_chars`` (about 4 characters a
  token) is that cap; the full output goes to a file the agent can read.
- No default command timeout was a top failure cause: a hung command
  stalls the run. ``command_timeout_s`` is the default, and an agent can
  ask for up to ``command_timeout_max_s`` on a call it knows is long.
  ``background=true`` is still there for things that never end.
- Compacting early (at 65K tokens) cost 1.5x and lost 24 points of
  success; never compacting changed nothing. So compaction waits until
  ``compact_at_percent`` of the model's context is used.

Context size is per model (``models``): a local model may have 8K or
256K. A size set here wins; otherwise the size the server reports for
the model on /v1/models, then ``default_context_tokens``.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

import httpx

from agent_knots.health import mistral_native_base_url
from agent_knots.storage.blobs import KEY_RUNS, get_blob, set_blob


@dataclass
class ModelInfo:
    """What agent-knots knows about one model, by model id."""
    # 0 = not set: use the size the server reports, or the default.
    context_tokens: int = 0
    # US dollars per million tokens. 0 = free (a local model) or unknown:
    # cost is only shown for models with a price.
    input_price: float = 0.0
    output_price: float = 0.0
    cached_price: float = 0.0


@dataclass
class RunSettings:
    # Tool output past this many characters is cut to its start and end,
    # and the whole of it saved to a file. 0 = never cut.
    tool_output_chars: int = 8000
    # Seconds a foreground command may run before it's stopped.
    command_timeout_s: int = 120
    # The most an agent may ask for on one command (timeout_seconds).
    command_timeout_max_s: int = 1800
    compaction: bool = True
    # Compact once the next call would fill this much of the context.
    compact_at_percent: int = 80
    # The newest messages are always kept word for word.
    keep_recent_messages: int = 12
    # Who writes the summary: "" = the session's own model, or a
    # provider name from Settings → Models.
    compaction_provider: str = ""
    context_offload: bool = False
    failover_provider: str = ""
    # For a model with no size here and none reported by its server.
    default_context_tokens: int = 32768
    max_turns: int = 0
    max_total_tokens: int = 0
    max_output_tokens: int = 0
    retry_attempts: int = 6
    retry_initial_delay_s: float = 4.0
    retry_max_delay_s: float = 240.0
    retry_jitter: str = "none"
    prompt_cache: bool = False
    prompt_cache_retention: str = ""
    models: dict[str, ModelInfo] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def request_limits(self) -> dict[str, int]:
        return {
            key: value
            for key, value in (
                ("turns", self.max_turns),
                ("total_tokens", self.max_total_tokens),
                ("output_tokens", self.max_output_tokens),
            )
            if value > 0
        }

    def make_retry_strategy(
        self, on_retry: Callable[[int, int, float], None] | None = None,
    ) -> Any:
        from strands import ExponentialBackoff

        from agent_knots.retry import ProviderRetryStrategy

        backoff = ExponentialBackoff(
            base_delay=self.retry_initial_delay_s,
            max_delay=self.retry_max_delay_s,
            jitter=self.retry_jitter,
        )
        return ProviderRetryStrategy(
            max_attempts=self.retry_attempts,
            backoff=backoff,
            on_retry=on_retry,
        )

    def model(self, model_id: str) -> ModelInfo:
        return self.models.get(bare_model(model_id)) or ModelInfo()


def bare_model(model_id: str) -> str:
    """Model ids are stored without a "provider/" prefix, so the same
    model is one entry however a profile spells it."""
    m = (model_id or "").strip()
    return m[len("openai/"):] if m.startswith("openai/") else m


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def from_dict(d: Any) -> RunSettings:
    s = RunSettings()
    if not isinstance(d, dict):
        return s
    for k, default in asdict(RunSettings()).items():
        if k == "models" or k not in d:
            continue
        try:
            setattr(s, k, type(default)(d[k]))
        except (TypeError, ValueError):
            pass
    models = d.get("models")
    if isinstance(models, dict):
        for mid, info in models.items():
            if not isinstance(mid, str) or not mid.strip() or not isinstance(info, dict):
                continue
            m = ModelInfo()
            for k, default in asdict(ModelInfo()).items():
                if k in info:
                    try:
                        setattr(m, k, type(default)(info[k] or 0))
                    except (TypeError, ValueError):
                        pass
            m.context_tokens = int(_clamp(m.context_tokens, 0, 10_000_000))
            m.input_price = _clamp(m.input_price, 0, 10_000)
            m.output_price = _clamp(m.output_price, 0, 10_000)
            m.cached_price = _clamp(m.cached_price, 0, 10_000)
            s.models[bare_model(mid.strip())] = m
    if s.tool_output_chars:
        s.tool_output_chars = int(_clamp(s.tool_output_chars, 1000, 500_000))
    s.command_timeout_max_s = int(_clamp(s.command_timeout_max_s, 10, 7 * 24 * 3600))
    s.command_timeout_s = int(_clamp(s.command_timeout_s, 5, s.command_timeout_max_s))
    s.compact_at_percent = int(_clamp(s.compact_at_percent, 50, 95))
    s.keep_recent_messages = int(_clamp(s.keep_recent_messages, 4, 100))
    s.default_context_tokens = int(_clamp(s.default_context_tokens, 2048, 10_000_000))
    s.max_turns = int(_clamp(s.max_turns, 0, 100_000))
    s.max_total_tokens = int(_clamp(s.max_total_tokens, 0, 1_000_000_000))
    s.max_output_tokens = int(_clamp(s.max_output_tokens, 0, 1_000_000_000))
    s.retry_attempts = int(_clamp(s.retry_attempts, 1, 20))
    s.retry_initial_delay_s = float(_clamp(s.retry_initial_delay_s, 0, 3600))
    s.retry_max_delay_s = float(_clamp(s.retry_max_delay_s, 0, 86400))
    s.retry_max_delay_s = max(s.retry_initial_delay_s, s.retry_max_delay_s)
    if s.retry_jitter not in ("none", "full", "equal", "decorrelated"):
        s.retry_jitter = "none"
    if s.prompt_cache_retention not in ("", "in_memory", "24h"):
        s.prompt_cache_retention = ""
    return s


def load() -> RunSettings:
    return from_dict(get_blob(KEY_RUNS))


def save(settings: RunSettings) -> None:
    set_blob(KEY_RUNS, settings.to_dict())


# ── context size ─────────────────────────────────────────────────────────

# (base_url, model) -> (reported tokens or 0, when asked). The server's
# answer rarely changes, so it's asked at most every 10 minutes.
_reported: dict[tuple[str, str], tuple[int, float]] = {}
_reported_lock = threading.Lock()
_REPORT_TTL = 600.0


def reported_context(base_url: str | None, api_key: str, model_id: str, timeout: float = 3.0) -> int:
    """The context size the model's server reports on /v1/models, or 0.

    OpenAI itself reports none. llama.cpp-style servers report
    ``context_length`` (or ``meta.n_ctx``, or ``max_model_len`` for vLLM)
    on each model. Never raises: an offline server just reports 0."""
    if not base_url:
        return 0
    key = (base_url.rstrip("/"), bare_model(model_id))
    with _reported_lock:
        hit = _reported.get(key)
        if hit and time.time() - hit[1] < _REPORT_TTL:
            return hit[0]
    tokens = 0
    try:
        # httpx, as the model health check uses: some servers' front ends
        # refuse urllib's default user agent (a 403 from Cloudflare).
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        response = httpx.get(key[0] + "/models", headers=headers, timeout=timeout)
        if response.status_code == 404:
            native_base_url = mistral_native_base_url(key[0])
            if native_base_url is not None:
                response = httpx.get(
                    f"{native_base_url}/models", headers=headers, timeout=timeout
                )
        data = response.json()
        rows = data.get("data") if isinstance(data, dict) else None
        for row in rows or []:
            if not isinstance(row, dict) or bare_model(str(row.get("id", ""))) != key[1]:
                continue
            meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
            for v in (row.get("context_length"), row.get("max_context_length"),
                      row.get("max_model_len"), meta.get("n_ctx"), meta.get("n_ctx_train")):
                if isinstance(v, int) and v > 0:
                    tokens = v
                    break
            break
    except Exception:
        tokens = 0
    with _reported_lock:
        _reported[key] = (tokens, time.time())
    return tokens


def context_tokens(model_id: str, base_url: str | None = None, api_key: str = "",
                   settings: RunSettings | None = None) -> tuple[int, str]:
    """The context size to plan for, and where it came from:
    "set" (Settings → Models), "reported" (the server) or "default"."""
    s = settings or load()
    set_here = s.model(model_id).context_tokens
    if set_here:
        return set_here, "set"
    reported = reported_context(base_url, api_key, model_id)
    if reported:
        return reported, "reported"
    return s.default_context_tokens, "default"


def cost_usd(model_id: str, input_tokens: int, output_tokens: int, cached_tokens: int = 0,
             settings: RunSettings | None = None) -> float:
    """Dollars for one call at the prices set for its model, or 0."""
    m = (settings or load()).model(model_id)
    if not (m.input_price or m.output_price or m.cached_price):
        return 0.0
    uncached = max(0, input_tokens - cached_tokens)
    cached_rate = m.cached_price or m.input_price
    return (uncached * m.input_price + cached_tokens * cached_rate + output_tokens * m.output_price) / 1e6
