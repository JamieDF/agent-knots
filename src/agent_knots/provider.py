"""Model provider configuration.

API keys and model settings are resolved in this order of precedence:
  1. CLI flags (--api-key, --model, --base-url) — one-off overrides
  2. Environment variables (AGENT_KNOTS_API_KEY, AGENT_KNOTS_MODEL, AGENT_KNOTS_BASE_URL)
  3. Settings in state.db — persistent configuration

except that a saved provider picked as the default in Settings → Models
outranks the environment: picking one there is an explicit choice. The
environment's config is itself listed there as the "environment"
provider, and can be made the default again.

The settings agent section fields:
    default_model: openai/gpt-4o-mini
    api_key: sk-...
    base_url: https://api.minimax.io/v1   # optional, for non-OpenAI providers

For MiniMax specifically, use:
    export AGENT_KNOTS_MODEL=minimax-m2.7
    export AGENT_KNOTS_BASE_URL=https://api.minimax.io/v1
    export AGENT_KNOTS_API_KEY=<your-minimax-key>

Note: model IDs are passed as-is to strands.models.openai.OpenAIModel,
which does not strip a "provider/" prefix (that convention only means
something under a routing layer like litellm, which isn't used here
despite being a listed dependency) — use the bare model ID the target
API actually expects (e.g. "gpt-4o-mini", "minimax-m2.7"), not
"openai/gpt-4o-mini". Confirmed against a real MiniMax M2.7 call, which
400s on "unknown model" with the prefixed form.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import urlparse

# The name the environment-variable config goes by beside saved profiles.
ENV_PROVIDER = "environment"
_ENV_VARS = ("AGENT_KNOTS_MODEL", "AGENT_KNOTS_API_KEY", "AGENT_KNOTS_BASE_URL")
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})


def is_local_base_url(base_url: str | None) -> bool:
    """Return True when base_url points at a loopback server (e.g. Ollama,
    LM Studio, llama.cpp), which typically runs with no API key."""
    if not base_url:
        return False
    try:
        host = (urlparse(base_url).hostname or "").lower()
    except ValueError:
        return False
    return host in _LOCAL_HOSTS


def extract_message_text(content: object) -> str:
    """Extract plain answer text from an OpenAI-compatible message.content,
    handling both str and structured list chunks (e.g. Mistral native /v1
    thinking + text blocks)."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return str(content) if content else ""
    parts: list[str] = []
    for item in content:
        if isinstance(item, str):
            parts.append(item)
        elif isinstance(item, dict) and item.get("type") != "thinking":
            text = item.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "".join(parts)


@dataclass
class ProviderConfig:
    """Resolved model provider configuration."""
    model: str = "openai/gpt-4o-mini"
    api_key: str = ""
    base_url: str | None = None

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key) or is_local_base_url(self.base_url)


def resolve_provider(
    model: str = "",
    api_key: str = "",
    base_url: str | None = None,
) -> ProviderConfig:
    """Resolve provider config from CLI flags, env vars, and settings file.

    Args:
        model: CLI --model flag (highest priority if non-empty).
        api_key: CLI --api-key flag.
        base_url: CLI --base-url flag.

    Returns:
        ProviderConfig with the resolved values.
    """
    # Start with settings file (lowest priority).
    settings = _load_settings()

    cfg = {
        "model": settings.get("default_model", "openai/gpt-4o-mini"),
        "key": settings.get("api_key", ""),
        "url": settings.get("base_url", None),
    }
    # Env vars override settings file, unless a saved profile was picked
    # as the default (Settings → Models → Set default).
    if not settings.get("profile_is_default"):
        _apply_env(cfg)
    resolved_model, resolved_key, resolved_url = cfg["model"], cfg["key"], cfg["url"]

    # CLI flags override everything.
    if model:
        resolved_model = model
    if api_key:
        resolved_key = api_key
    if base_url is not None:
        resolved_url = base_url or None

    return ProviderConfig(
        model=resolved_model,
        api_key=resolved_key,
        base_url=resolved_url,
    )


def _apply_env(cfg: dict) -> None:
    if env_model := os.environ.get("AGENT_KNOTS_MODEL"):
        cfg["model"] = env_model
    if env_key := os.environ.get("AGENT_KNOTS_API_KEY"):
        cfg["key"] = env_key
    if env_url := os.environ.get("AGENT_KNOTS_BASE_URL"):
        cfg["url"] = env_url


def env_provider() -> ProviderConfig | None:
    """The provider the environment variables describe, or None if none
    of them is set. A variable that isn't set falls back to settings."""
    if not any(os.environ.get(v) for v in _ENV_VARS):
        return None
    settings = _load_settings()
    cfg = {"model": settings.get("default_model") or "openai/gpt-4o-mini",
           "key": settings.get("api_key", ""), "url": settings.get("base_url") or None}
    _apply_env(cfg)
    return ProviderConfig(model=cfg["model"], api_key=cfg["key"], base_url=cfg["url"])


def _load_settings() -> dict[str, str]:
    """Load the agent section from settings, if present."""
    from agent_knots.settings import load as load_settings

    s = load_settings()
    return {
        "default_model": s.agent.default_model,
        "api_key": s.agent.api_key,
        "base_url": s.agent.base_url,
        "profile_is_default": any(p.name == s.default_provider for p in s.providers),
    }


def resolve_provider_profile(name: str) -> ProviderConfig | None:
    """Look up a named provider profile from settings and return it
    as a ProviderConfig, or None if the profile doesn't exist.

    Used by the tiered provider resolution in SessionManager (per-role
    and per-workspace overrides reference a profile by name rather than
    duplicating keys). A profile with no api_key is returned as-is — the
    caller (resolve_provider / start) handles the "not configured" check.
    """
    if not name:
        return None
    if name == ENV_PROVIDER:
        return env_provider()
    from agent_knots.settings import load as load_settings

    s = load_settings()
    for profile in s.providers:
        if profile.name == name:
            return ProviderConfig(
                model=profile.model or s.agent.default_model,
                api_key=profile.api_key,
                base_url=profile.base_url or None,
            )
    return None
