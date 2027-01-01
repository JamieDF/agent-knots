"""Settings, provider profiles, integrations, usage, and policy routes.

Grouped together (rather than one router per Pydantic model) since
they're all app-wide configuration surfaces read/written by the same
Settings screen, unlike task/agent/vault which are separate domains
with their own stores.
"""

import time
from dataclasses import asdict

from fastapi import APIRouter, HTTPException

from agent_knots import provider as provider_module
from agent_knots import settings
from agent_knots import usage as usage_module
from agent_knots.cockpit.web.decorators import raises_as
from agent_knots.cockpit.web.models import (
    AddProviderRequest,
    ProbeProviderModelsRequest,
    SaveIntegrationsRequest,
    SaveSettingsRequest,
    UpdatePolicyRequest,
)
from agent_knots.config import workspaces_root
from agent_knots.gitutil import gh_available
from agent_knots.health import mistral_native_base_url
from agent_knots.policies.store import PolicyStore


def _provider_name(value: str) -> str:
    name = value.strip()
    if not name or name == provider_module.ENV_PROVIDER or "/" in name or "\\" in name:
        raise HTTPException(
            status_code=400,
            detail="Provider name must be non-empty, valid, and not 'environment'",
        )
    return name


def _is_masked_key(value: str) -> bool:
    return "..." in value or bool(value) and set(value) == {"*"}


def _providers_to_response(s: settings.Settings) -> list[dict]:
    """Saved provider profiles, plus (if none are saved yet but a legacy
    single-provider config already exists) a synthetic 'default' entry
    so existing installs don't see an empty list. Never returns a raw
    api_key — only whether one is set."""
    if s.providers:
        names = {p.name for p in s.providers}
        out = [
            {
                "name": p.name, "model": p.model, "base_url": p.base_url,
                "key_set": bool(p.api_key), "is_default": p.name == s.default_provider,
                "from_env": False,
            }
            for p in s.providers
        ]
        # The environment variables' config, listed so it can be tested,
        # made the default again, or copied into the app to edit.
        env = provider_module.env_provider()
        if env is not None:
            out.append({
                "name": provider_module.ENV_PROVIDER, "model": env.model, "base_url": env.base_url or "",
                "key_set": bool(env.api_key), "is_default": s.default_provider not in names,
                "from_env": True,
            })
        return out
    if s.agent.api_key:
        return [{
            "name": "default", "model": s.agent.default_model, "base_url": s.agent.base_url,
            "key_set": True, "is_default": True,
        }]
    return []


def _policy_to_response(p) -> dict:
    return {
        "key": p.key, "label": p.label, "description": p.description,
        "enabled": p.enabled, "value": p.value, "enforced": p.enforced,
    }


def create_router() -> APIRouter:
    router = APIRouter()

    @router.get("/api/settings")
    async def get_settings():
        """Return current settings (API key masked).

        "configured" reflects whether a session could actually be started
        right now — CLI flags aren't relevant here, but env vars are, so
        this checks the same resolve_provider() precedence SessionManager
        uses rather than only the settings file. Otherwise a GUI user who
        configured via AGENT_KNOTS_API_KEY would get stuck behind the
        setup wizard even though sessions would actually work.
        """
        s = settings.load()
        return {
            "configured": provider_module.resolve_provider().is_configured,
            "agent": {
                "default_model": s.agent.default_model,
                "api_key": settings.mask_key(s.agent.api_key),
                "base_url": s.agent.base_url,
                "default_mode": s.agent.default_mode,
                "runtime": s.agent.runtime,
            },
            "providers": _providers_to_response(s),
            "default_provider": s.default_provider,
            "routing": {
                "lead": s.lead_provider,
                "lead_model": s.lead_model,
                "agents": s.agent_provider,
                "agent_model": s.agent_model,
                "offline": s.offline_policy,
            },
            "integrations": {
                "phone_push": s.integrations.phone_push,
            },
            "wastebin": {
                "retention_days": s.wastebin.retention_days,
            },
            "finish": {
                "action": s.finish_action,
                "when": s.finish_when,
                # So the UI can disable "open pull request" rather than
                # offer something that always fails at the point of use.
                "gh_available": gh_available(),
                "merged_cleanup": s.merged_cleanup,
            },
            "workspaces": {
                # The configured override ("" when unset) alongside the
                # path actually in force, so the Settings screen can
                # show where clones really land without the user having
                # to work out the default themselves.
                "root": s.workspaces_root,
                "resolved_root": str(workspaces_root()),
            },
        }

    @router.get("/api/settings/appearance")
    async def get_appearance():
        return asdict(settings.load().appearance)

    @router.put("/api/settings/appearance")
    async def save_appearance(body: dict):
        """Change any of theme, palette, font, mode, text_size,
        content_width. Unknown values are refused, not silently dropped."""
        s = settings.load()
        merged = {**asdict(s.appearance), **body}
        checked = asdict(settings._appearance_from(merged))
        bad = sorted(k for k in body if k not in checked or checked[k] != body[k])
        if bad:
            raise HTTPException(status_code=422, detail=f"Invalid appearance value(s): {', '.join(bad)}")
        s.appearance = settings.AppearanceSettings(**checked)
        settings.save(s)
        return checked

    @router.put("/api/settings")
    async def save_settings(body: SaveSettingsRequest):
        """Save settings. Empty fields preserve existing values."""
        s = settings.load()

        if body.default_model:
            s.agent.default_model = body.default_model
        if body.base_url:
            s.agent.base_url = body.base_url
        if body.default_mode:
            s.agent.default_mode = body.default_mode
        if body.runtime:
            from agent_knots.session.runtime import set_runtime_type

            s.agent.runtime = body.runtime
            set_runtime_type(body.runtime)

        # Only update API key if a real value was provided (not masked).
        masked_key = _is_masked_key(body.api_key)
        if body.api_key and not masked_key:
            s.agent.api_key = body.api_key

        if body.provider_name is not None:
            name = _provider_name(body.provider_name)
            profile = next((p for p in s.providers if p.name == name), None)
            if profile is None:
                profile = settings.ProviderProfile(name=name)
                s.providers.append(profile)
            s.agent.base_url = body.base_url
            profile.model = s.agent.default_model
            profile.base_url = body.base_url
            if body.api_key and not masked_key:
                profile.api_key = body.api_key
            elif provider_module.is_local_base_url(body.base_url) and not body.api_key:
                profile.api_key = ""
            s.agent.api_key = profile.api_key
            s.default_provider = name

        if body.wastebin_retention_days is not None:
            s.wastebin.retention_days = body.wastebin_retention_days

        if body.workspaces_root is not None:
            s.workspaces_root = body.workspaces_root.strip()

        # Validated rather than trusted: these drive a git operation, and
        # an unrecognised value would otherwise fall through to "do
        # nothing" at the point a user expects work to be landed.
        if body.finish_action is not None:
            if body.finish_action not in settings.FINISH_ACTIONS:
                raise HTTPException(
                    status_code=400,
                    detail=f"finish_action must be one of {', '.join(settings.FINISH_ACTIONS)}",
                )
            s.finish_action = body.finish_action
        if body.finish_when is not None:
            if body.finish_when not in settings.FINISH_WHEN:
                raise HTTPException(
                    status_code=400,
                    detail=f"finish_when must be one of {', '.join(settings.FINISH_WHEN)}",
                )
            s.finish_when = body.finish_when
        if body.merged_cleanup is not None:
            if body.merged_cleanup not in settings.MERGED_CLEANUP:
                raise HTTPException(
                    status_code=400,
                    detail=f"merged_cleanup must be one of {', '.join(settings.MERGED_CLEANUP)}",
                )
            s.merged_cleanup = body.merged_cleanup

        settings.save(s)
        return {"status": "ok", "configured": provider_module.resolve_provider().is_configured}

    @router.post("/api/settings/providers")
    async def add_provider(body: AddProviderRequest):
        """Save a named provider profile. Doesn't touch resolve_provider()'s
        active config — only 'Set default' below does that."""
        s = settings.load()
        name = _provider_name(body.name)
        if any(p.name == name for p in s.providers):
            raise HTTPException(status_code=409, detail=f"Provider {name!r} already exists")
        s.providers.append(settings.ProviderProfile(
            name=name, model=body.model, api_key=body.api_key, base_url=body.base_url,
        ))
        settings.save(s)
        return {"providers": _providers_to_response(s)}

    @router.delete("/api/settings/providers/{name}")
    async def delete_provider(name: str):
        s = settings.load()
        remaining = [p for p in s.providers if p.name != name]
        if len(remaining) == len(s.providers):
            raise HTTPException(status_code=404, detail="Provider not found")
        s.providers = remaining
        if s.default_provider == name:
            s.default_provider = ""
        # Anything routed to it goes back to the default.
        if s.lead_provider == name:
            s.lead_provider = ""
            s.lead_model = ""
        if s.agent_provider == name:
            s.agent_provider = ""
            s.agent_model = ""
        settings.save(s)
        return {"providers": _providers_to_response(s)}

    @router.patch("/api/settings/providers/{name}")
    @raises_as(404)
    async def update_provider(name: str, body: dict):
        """Update a saved provider profile's fields (model, api_key,
        base_url). Used by the model browser's "Use" button to set the
        active model without re-entering the key."""
        s = settings.load()
        profile = next((p for p in s.providers if p.name == name), None)
        if profile is None:
            raise HTTPException(status_code=404, detail="Provider not found")
        if "model" in body:
            profile.model = body["model"]
        if "base_url" in body:
            profile.base_url = body["base_url"]
        # Only update the key if a real value is provided (not masked).
        if "api_key" in body and body["api_key"] and not _is_masked_key(body["api_key"]):
            profile.api_key = body["api_key"]
        # If this provider is the active default, sync the agent config
        # so the change takes effect immediately.
        if s.default_provider == name:
            s.agent.default_model = profile.model
            s.agent.base_url = profile.base_url
            s.agent.api_key = profile.api_key
        settings.save(s)
        return {"providers": _providers_to_response(s)}

    @router.post("/api/settings/providers/{name}/default")
    async def set_default_provider(name: str):
        """Make a saved provider profile the active one — copies its
        model/key/url into `agent`, which is what resolve_provider()
        actually reads. A saved profile picked here outranks the
        environment variables; "environment" hands it back to them."""
        s = settings.load()
        if name == provider_module.ENV_PROVIDER:
            # Back to the environment variables' config: no saved profile
            # is the default, so resolve_provider() lets them win again.
            if provider_module.env_provider() is None:
                raise HTTPException(status_code=404, detail="No provider is set by environment variables")
            s.default_provider = name
            settings.save(s)
            return {"status": "ok", "default_provider": name}
        profile = next((p for p in s.providers if p.name == name), None)
        if profile is None:
            raise HTTPException(status_code=404, detail="Provider not found")
        s.agent.default_model = profile.model
        s.agent.api_key = profile.api_key
        s.agent.base_url = profile.base_url
        s.default_provider = name
        settings.save(s)
        return {"status": "ok", "default_provider": name}

    @router.post("/api/settings/providers/environment/copy")
    async def copy_env_provider(body: dict):
        """Save the environment variables' provider as a profile, so it
        can be edited in the app. The key is copied server-side; it never
        goes to the browser."""
        env = provider_module.env_provider()
        if env is None:
            raise HTTPException(status_code=404, detail="No provider is set by environment variables")
        name = _provider_name(str(body.get("name") or ""))
        s = settings.load()
        if any(p.name == name for p in s.providers):
            raise HTTPException(status_code=409, detail=f"Provider {name!r} already exists")
        s.providers.append(settings.ProviderProfile(
            name=name, model=env.model, api_key=env.api_key, base_url=env.base_url or "",
        ))
        settings.save(s)
        return {"providers": _providers_to_response(s)}

    @router.put("/api/settings/routing")
    async def save_routing(body: dict):
        """Who runs what: the lead's provider, spawned agents' provider,
        and what to do when a provider is offline. Provider names must be
        saved profiles, "environment", or "" for the default."""
        s = settings.load()
        known = {p.name for p in s.providers}
        if provider_module.env_provider() is not None:
            known.add(provider_module.ENV_PROVIDER)
        for field_name, key in (("lead_provider", "lead"), ("agent_provider", "agents")):
            if key in body:
                value = str(body[key] or "")
                if value and value not in known:
                    raise HTTPException(status_code=400, detail=f"No provider named {value!r}")
                setattr(s, field_name, value)
        for field_name, key in (("lead_model", "lead_model"), ("agent_model", "agent_model")):
            if key in body:
                setattr(s, field_name, str(body[key] or "").strip())
        if "offline" in body:
            if body["offline"] not in settings.OFFLINE_POLICIES:
                raise HTTPException(status_code=400, detail=f"offline must be one of {', '.join(settings.OFFLINE_POLICIES)}")
            s.offline_policy = body["offline"]
        settings.save(s)
        return {
            "routing": {
                "lead": s.lead_provider,
                "lead_model": s.lead_model,
                "agents": s.agent_provider,
                "agent_model": s.agent_model,
                "offline": s.offline_policy,
            }
        }

    async def _fetch_models_list(base_url: str, api_key: str) -> list[dict]:
        """Query an OpenAI-compatible GET /models endpoint, including
        Mistral's /v1/models fallback."""
        from openai import APIStatusError, AsyncOpenAI

        resolved_url = base_url or "https://api.openai.com/v1"
        effective_key = api_key or ("local" if provider_module.is_local_base_url(resolved_url) else "")
        client = AsyncOpenAI(api_key=effective_key, base_url=resolved_url)
        try:
            response = await client.models.list()
        except APIStatusError as e:
            native_base_url = mistral_native_base_url(resolved_url)
            if e.status_code != 404 or native_base_url is None:
                raise
            client = AsyncOpenAI(api_key=effective_key, base_url=native_base_url)
            response = await client.models.list()
        seen: set[str] = set()
        models_out: list[dict] = []
        for m in response.data:
            mid = getattr(m, "id", "")
            if not mid or mid in seen:
                continue
            seen.add(mid)
            models_out.append({"id": mid, "owned_by": getattr(m, "owned_by", "") or ""})
        return models_out

    @router.post("/api/settings/providers/models")
    async def probe_provider_models(body: ProbeProviderModelsRequest):
        """Stateless provider probe & model discovery used by the Setup
        Wizard and "+ Add provider" before saving a profile.

        Distinguishes auth errors (401), endpoints without /models (422,
        so the UI can offer manual model entry), and connection errors (502).
        """
        from openai import APIConnectionError, APIStatusError, APITimeoutError

        base_url = body.base_url.strip()
        api_key = body.api_key.strip()
        label = body.provider_name.strip() or base_url or "provider"

        # Allow editing a saved provider to re-probe without re-typing its key.
        if (not api_key or _is_masked_key(api_key)) and body.provider_name.strip():
            s = settings.load()
            saved = next((p for p in s.providers if p.name == body.provider_name.strip()), None)
            if saved is not None:
                api_key = saved.api_key
                if not base_url:
                    base_url = saved.base_url

        resolved_url = base_url or "https://api.openai.com/v1"
        if not api_key and not provider_module.is_local_base_url(resolved_url):
            raise HTTPException(status_code=400, detail=f"API key is required for {label}.")

        started = time.monotonic()
        try:
            models_out = await _fetch_models_list(resolved_url, api_key)
        except APIStatusError as e:
            if e.status_code in (401, 403):
                raise HTTPException(
                    status_code=401,
                    detail=f"API key rejected by {label} (HTTP {e.status_code}).",
                )
            if e.status_code in (404, 405, 501):
                raise HTTPException(
                    status_code=422,
                    detail=f"{label} does not expose an OpenAI-compatible /models list.",
                )
            raise HTTPException(
                status_code=400,
                detail=f"Could not list models from {label} (HTTP {e.status_code}).",
            )
        except (APIConnectionError, APITimeoutError, OSError) as e:
            raise HTTPException(
                status_code=502,
                detail=f"Could not reach {label}: {e}",
            )
        except Exception as e:
            raise HTTPException(
                status_code=400,
                detail=f"Could not list models from {label}: {e}",
            )
        return {
            "models": models_out,
            "latency_ms": round((time.monotonic() - started) * 1000),
        }

    @router.get("/api/settings/providers/{name}/models")
    @raises_as(400)
    async def list_provider_models(name: str):
        """Query a saved provider's API for its available models via the
        OpenAI-compatible GET /v1/models endpoint. Bypasses Strands (which
        has no model-listing surface) and constructs an openai client
        directly from the profile's key/url.

        Will fail cleanly on providers that aren't OpenAI-compatible
        (e.g. Anthropic's native API) — surfaced as a 400 with a message
        the frontend shows to the user.
        """
        s = settings.load()
        profile = next((p for p in s.providers if p.name == name), None)
        if profile is None:
            raise HTTPException(status_code=404, detail="Provider not found")
        if not profile.api_key and not provider_module.is_local_base_url(profile.base_url):
            raise HTTPException(status_code=400, detail="Provider has no API key set")

        try:
            models_out = await _fetch_models_list(profile.base_url, profile.api_key)
            return {"models": models_out}
        except Exception as e:
            raise HTTPException(
                status_code=400,
                detail=f"Could not list models from {name}: {e}",
            )

    @router.put("/api/integrations")
    async def save_integrations(body: SaveIntegrationsRequest):
        s = settings.load()
        if body.phone_push is not None:
            s.integrations.phone_push = body.phone_push
        settings.save(s)
        return {"status": "ok"}

    @router.get("/api/usage")
    async def get_usage():
        return usage_module.summary()

    @router.get("/api/policies")
    async def list_policies():
        return {"policies": [_policy_to_response(p) for p in PolicyStore().list()]}

    @router.patch("/api/policies/{key}")
    @raises_as(404)
    async def update_policy(key: str, body: UpdatePolicyRequest):
        policy = PolicyStore().update(key, **body.model_dump(exclude_unset=True))
        return _policy_to_response(policy)

    return router
