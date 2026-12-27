"""Global settings store — SQLite config blob in state.db.

Settings are layered: the blob is the source of truth. Env vars can
override at runtime (see provider.py), but the GUI setup wizard writes
directly here.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from agent_knots.storage.blobs import KEY_SETTINGS, get_blob, set_blob


@dataclass
class AgentSettings:
    default_model: str = "openai/gpt-4o-mini"
    api_key: str = ""
    base_url: str = ""
    default_mode: str = "agent"
    runtime: str = "inprocess"


@dataclass
class ProviderProfile:
    """A named, saved model-provider config. `agent` above always holds
    whichever profile is currently active — "Set default" on the
    Settings screen copies a profile's fields into `agent` rather than
    resolve_provider() having to know about the list at all, so the
    existing precedence logic in resolve_provider() stays untouched."""
    name: str
    model: str = ""
    api_key: str = ""
    base_url: str = ""


@dataclass
class IntegrationsSettings:
    """Config-only — no OAuth flow or push infra exists yet. Persisted
    so the Settings screen has something real to toggle and read back.

    `github_pr_on_review` used to live here as a stub with nothing
    behind it. It's gone: its name baked in a timing (fire on entering
    review) that publishes unapproved work, and the behaviour it hinted
    at is now `finish_action` / `finish_when` below.
    """
    phone_push: bool = False


# How a task's branch gets finished once its work is approved, and when.
# Two axes rather than one setting, because they're genuinely
# independent: *what* lands the work, and *whether* you press a button.
FINISH_ACTIONS = ("merge", "pull_request", "none")
FINISH_WHEN = ("manual", "on_approve")
# What happens to a task's worktree and branch once its work is merged
# (locally, or through a pull request that gh reports merged).
MERGED_CLEANUP = ("worktree_and_branch", "worktree", "keep")


@dataclass
class WastebinSettings:
    """0 = keep stopped-session tombstones (and their leftover
    branches/workdirs) forever; otherwise WastebinStore.list() purges
    anything older than this on every read."""
    retention_days: int = 30


# Appearance (Settings → Appearance). A theme is shape and type, a
# palette is colour; any theme goes with any palette. The frontend holds
# the actual values (theme/appearance.ts); these are just the names.
THEMES = ("atelier", "console", "workshop", "editorial")
PALETTES = ("violet", "terminal", "paper", "tide")
FONTS = ("theme", "inter", "plex", "atkinson", "system")
MODES = ("system", "light", "dark")
TEXT_SIZES = (0.875, 1.0, 1.125, 1.25, 1.375)
CONTENT_WIDTHS = ("compact", "comfortable", "wide")


@dataclass
class AppearanceSettings:
    """Saved server-side so a look follows you to every device; "system"
    mode still resolves per device."""
    theme: str = "atelier"
    palette: str = "violet"
    font: str = "theme"
    mode: str = "system"
    text_size: float = 1.0
    content_width: str = "comfortable"


def _appearance_from(data: object) -> AppearanceSettings:
    """Unknown or missing values fall back to the default, field by field."""
    d = data if isinstance(data, dict) else {}
    a = AppearanceSettings()
    for name, allowed in (("theme", THEMES), ("palette", PALETTES), ("font", FONTS),
                          ("mode", MODES), ("text_size", TEXT_SIZES),
                          ("content_width", CONTENT_WIDTHS)):
        if d.get(name) in allowed:
            setattr(a, name, d[name])
    return a


@dataclass
class Settings:
    agent: AgentSettings = field(default_factory=AgentSettings)
    providers: list[ProviderProfile] = field(default_factory=list)
    default_provider: str = ""
    integrations: IntegrationsSettings = field(default_factory=IntegrationsSettings)
    wastebin: WastebinSettings = field(default_factory=WastebinSettings)
    # "" = let config.workspaces_root() pick the default. Read only by
    # that function, which is also why this is a bare path string rather
    # than a nested section — there's nothing else to group it with.
    workspaces_root: str = ""
    # "" = config.DEFAULT_PLAYGROUND_REPO. Override to point the
    # playground at a fork, or at a local path while developing.
    playground_repo: str = ""
    # Global default for how tasks get finished; a workspace can
    # override either. "merge" suits a solo local repo, "pull_request" a
    # team repo with a protected mainline — merging locally into a
    # protected branch just fails on push.
    finish_action: str = "merge"
    finish_when: str = "manual"
    appearance: AppearanceSettings = field(default_factory=AppearanceSettings)
    # Who runs what (Settings → Models). Provider names; "" = the default.
    # Optional per-role model overrides let one provider (and API key)
    # serve multiple models across roles. A workflow role or a workspace's
    # provider still outranks these.
    lead_provider: str = ""
    lead_model: str = ""
    agent_provider: str = ""
    agent_model: str = ""
    # When the provider an agent is about to start on is offline.
    offline_policy: str = "try"
    # See MERGED_CLEANUP.
    merged_cleanup: str = "worktree_and_branch"


# "try": start it anyway (requests fail until it's back). "fallback":
# start it on another provider that's online. "stop": don't start it,
# and say why.
OFFLINE_POLICIES = ("try", "fallback", "stop")


def load() -> Settings:
    """Load settings from state.db. Returns defaults if unset."""
    data = get_blob(KEY_SETTINGS)
    if not isinstance(data, dict):
        return Settings()

    agent_data = data.get("agent", {})
    agent = AgentSettings(
        default_model=agent_data.get("default_model", AgentSettings.default_model),
        api_key=agent_data.get("api_key", ""),
        base_url=agent_data.get("base_url", ""),
        default_mode=agent_data.get("default_mode", "agent"),
        runtime=agent_data.get("runtime", "inprocess"),
    )

    providers = [
        ProviderProfile(
            name=p.get("name", ""), model=p.get("model", ""),
            api_key=p.get("api_key", ""), base_url=p.get("base_url", ""),
        )
        for p in data.get("providers", [])
        if isinstance(p, dict)
    ]

    integrations_data = data.get("integrations", {})
    integrations = IntegrationsSettings(
        phone_push=integrations_data.get("phone_push", False),
    )

    wastebin_data = data.get("wastebin", {})
    wastebin = WastebinSettings(
        retention_days=wastebin_data.get(
            "retention_days", WastebinSettings.retention_days,
        ),
    )

    return Settings(
        agent=agent,
        providers=providers,
        default_provider=data.get("default_provider", ""),
        integrations=integrations,
        wastebin=wastebin,
        workspaces_root=data.get("workspaces_root", ""),
        playground_repo=data.get("playground_repo", ""),
        finish_action=data.get("finish_action", "merge"),
        finish_when=data.get("finish_when", "manual"),
        appearance=_appearance_from(data.get("appearance")),
        lead_provider=str(data.get("lead_provider") or ""),
        lead_model=str(data.get("lead_model") or ""),
        agent_provider=str(data.get("agent_provider") or ""),
        agent_model=str(data.get("agent_model") or ""),
        offline_policy=data.get("offline_policy") if data.get("offline_policy") in OFFLINE_POLICIES else "try",
        merged_cleanup=(
            data.get("merged_cleanup") if data.get("merged_cleanup") in MERGED_CLEANUP
            else "worktree_and_branch"
        ),
    )


def save(settings: Settings) -> None:
    """Persist settings to state.db."""
    data = {
        "agent": asdict(settings.agent),
        "providers": [asdict(p) for p in settings.providers],
        "default_provider": settings.default_provider,
        "integrations": asdict(settings.integrations),
        "wastebin": asdict(settings.wastebin),
        "workspaces_root": settings.workspaces_root,
        "playground_repo": settings.playground_repo,
        "finish_action": settings.finish_action,
        "finish_when": settings.finish_when,
        "appearance": asdict(settings.appearance),
        "lead_provider": settings.lead_provider,
        "lead_model": settings.lead_model,
        "agent_provider": settings.agent_provider,
        "agent_model": settings.agent_model,
        "offline_policy": settings.offline_policy,
        "merged_cleanup": settings.merged_cleanup,
    }
    set_blob(KEY_SETTINGS, data)


def mask_key(key: str) -> str:
    """Return a masked version of an API key for display."""
    if not key:
        return ""
    if len(key) <= 8:
        return "*" * len(key)
    return key[:4] + "..." + key[-4:]
