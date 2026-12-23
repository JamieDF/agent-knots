"""Model health: is each configured model provider answering right now?

The sidebar shows one row per provider. A provider counts as online
when its OpenAI-compatible `GET /models` answers within a few seconds.
Results are cached briefly so every open tab polling the sidebar
doesn't turn into a stream of probes against someone's model box."""

import asyncio
import time
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter

from agent_knots import provider as provider_module
from agent_knots import settings

CACHE_SECONDS = 30
PROBE_TIMEOUT = 4.0

_cache: dict[str, object] = {"at": 0.0, "models": []}
# Tests swap in an httpx.MockTransport; None means real network.
_transport: httpx.AsyncBaseTransport | None = None
_lock = asyncio.Lock()


def _host(base_url: str | None) -> str:
    if not base_url:
        return "api.openai.com"
    parsed = urlparse(base_url)
    return parsed.netloc or base_url


def _model_label(model: str) -> str:
    """`openai/qwen3.8-flash` → `qwen3.8-flash`; long GGUF file names
    keep only their first part so the sidebar row stays readable."""
    name = model.split("/")[-1]
    return name.split("-00001-of-")[0].removesuffix(".gguf")


def configured_providers() -> list[dict]:
    """Saved provider profiles plus the environment's ("environment"),
    default first. With none saved, the one provider resolved from
    settings and the environment, as "primary"."""
    s = settings.load()
    if s.providers:
        names = {p.name for p in s.providers}
        out = [{"name": p.name, "model": p.model or s.agent.default_model,
                "base_url": p.base_url or None, "api_key": p.api_key,
                "is_default": p.name == s.default_provider} for p in s.providers]
        # The environment's config, beside the saved ones. It's the
        # default unless a saved one was picked.
        env = provider_module.env_provider()
        if env is not None and env.is_configured:
            out.append({"name": provider_module.ENV_PROVIDER, "model": env.model, "base_url": env.base_url,
                        "api_key": env.api_key, "is_default": s.default_provider not in names})
        out.sort(key=lambda p: not p["is_default"])
        return out
    p = provider_module.resolve_provider()
    if not p.is_configured:
        return []
    return [{"name": "primary", "model": p.model, "base_url": p.base_url,
             "api_key": p.api_key, "is_default": True}]


async def _probe(client: httpx.AsyncClient, p: dict) -> dict:
    base = (p["base_url"] or "https://api.openai.com/v1").rstrip("/")
    started = time.monotonic()
    state = "offline"
    try:
        headers = {"Authorization": f"Bearer {p['api_key']}"}
        r = await client.get(f"{base}/models", headers=headers)
        parsed = urlparse(base)
        if r.status_code == 404 and parsed.hostname == "api.mistral.ai" and parsed.path == "/openai/v1":
            r = await client.get(f"{parsed.scheme}://{parsed.netloc}/v1/models", headers=headers)
        # Any answer from the server means it's up; a 401 means the key
        # is wrong, which is worth saying rather than calling it offline.
        state = "online" if r.status_code < 400 else ("key rejected" if r.status_code in (401, 403) else "error")
    except (httpx.HTTPError, OSError):
        state = "offline"
    return {
        "name": p["name"],
        "host": _host(p["base_url"]),
        "model": _model_label(p["model"]),
        "is_default": p["is_default"],
        "state": state,
        "latency_ms": round((time.monotonic() - started) * 1000),
    }


async def check_models(force: bool = False) -> list[dict]:
    async with _lock:
        if not force and time.monotonic() - float(_cache["at"]) < CACHE_SECONDS:
            return list(_cache["models"])  # type: ignore[arg-type]
        providers = configured_providers()
        async with httpx.AsyncClient(timeout=PROBE_TIMEOUT, transport=_transport) as client:
            models = list(await asyncio.gather(*(_probe(client, p) for p in providers)))
        _cache.update(at=time.monotonic(), models=models)
        return models


def create_router() -> APIRouter:
    router = APIRouter()

    @router.get("/api/models/health")
    async def models_health(refresh: bool = False):
        return {"models": await check_models(force=refresh)}

    return router
