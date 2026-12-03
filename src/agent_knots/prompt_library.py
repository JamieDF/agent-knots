"""The prompt catalogue: every save of a prompt kept as a version you can
restore, plus named saves you can switch between.

"A prompt" here is one of the texts on Settings → Prompts: your
instructions (key "custom_instructions") or a built-in (prompts.BUILTINS).
Versions are recorded by apply_text(), the one way the Prompts page
changes a prompt, so history never misses a save. The newest
MAX_VERSIONS per prompt are kept; named saves stay until deleted.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass
from typing import Any

from agent_knots import prompts
from agent_knots.storage.blobs import KEY_PROMPT_LIBRARY, get_blob, set_blob

CUSTOM_INSTRUCTIONS = "custom_instructions"
MAX_VERSIONS = 50
MAX_SAVES = 200


def prompt_keys() -> tuple[str, ...]:
    return (CUSTOM_INSTRUCTIONS, *prompts.BUILTINS)


def prompt_label(key: str) -> str:
    if key == CUSTOM_INSTRUCTIONS:
        return "Your instructions"
    return prompts.BUILTINS[key].label


def _check(key: str) -> None:
    if key not in prompt_keys():
        raise KeyError(key)


@dataclass
class Version:
    id: str
    key: str
    text: str
    saved_at: float
    # "edit", "reset", "restore" or "saved:<name>" (a named save put to use).
    how: str = "edit"


@dataclass
class SavedPrompt:
    id: str
    key: str
    name: str
    text: str
    saved_at: float


def _load() -> dict[str, Any]:
    data = get_blob(KEY_PROMPT_LIBRARY)
    if not isinstance(data, dict):
        data = {}
    versions = data.get("versions")
    saved = data.get("saved")
    return {
        "versions": versions if isinstance(versions, dict) else {},
        "saved": saved if isinstance(saved, list) else [],
    }


def _version_from(d: Any) -> Version | None:
    if not isinstance(d, dict) or not isinstance(d.get("text"), str):
        return None
    return Version(id=str(d.get("id", "")), key=str(d.get("key", "")), text=d["text"],
                   saved_at=float(d.get("saved_at", 0)), how=str(d.get("how", "edit")))


def _saved_from(d: Any) -> SavedPrompt | None:
    if not isinstance(d, dict) or not isinstance(d.get("text"), str):
        return None
    return SavedPrompt(id=str(d.get("id", "")), key=str(d.get("key", "")), name=str(d.get("name", "")),
                       text=d["text"], saved_at=float(d.get("saved_at", 0)))


# ── reading and changing a prompt ────────────────────────────────────────


def current_text(key: str, config: prompts.PromptConfig | None = None) -> str:
    _check(key)
    config = config if config is not None else prompts.load_config()
    if key == CUSTOM_INSTRUCTIONS:
        return config.custom_instructions
    return prompts.builtin_text(key, config)


def apply_text(
    config: prompts.PromptConfig, key: str, text: str | None, how: str = "edit",
) -> bool:
    """Change one prompt in config (None = back to the default) and, if it
    actually changed, record the result as a version. The caller saves
    config. Returns whether anything changed."""
    _check(key)
    before = current_text(key, config)
    if key == CUSTOM_INSTRUCTIONS:
        config.custom_instructions = text or ""
    else:
        prompts.set_override(config, key, text)
    after = current_text(key, config)
    if after == before:
        return False
    _record(key, after, "reset" if text is None else how)
    return True


def _record(key: str, text: str, how: str) -> None:
    data = _load()
    history = [v for v in data["versions"].get(key, []) if isinstance(v, dict)]
    history.append(asdict(Version(id=uuid.uuid4().hex[:10], key=key, text=text,
                                  saved_at=time.time(), how=how)))
    data["versions"][key] = history[-MAX_VERSIONS:]
    set_blob(KEY_PROMPT_LIBRARY, data)


# ── history ──────────────────────────────────────────────────────────────


def versions(key: str) -> list[Version]:
    """Newest first."""
    _check(key)
    out = [v for v in map(_version_from, _load()["versions"].get(key, [])) if v is not None]
    return list(reversed(out))


def restore(key: str, version_id: str) -> prompts.PromptConfig:
    found = next((v for v in versions(key) if v.id == version_id), None)
    if found is None:
        raise LookupError(version_id)
    config = prompts.load_config()
    if apply_text(config, key, found.text, how="restore"):
        prompts.save_config(config)
    return config


# ── named saves ──────────────────────────────────────────────────────────


def saved(key: str | None = None) -> list[SavedPrompt]:
    """Newest first, optionally for one prompt."""
    out = [s for s in map(_saved_from, _load()["saved"]) if s is not None]
    if key is not None:
        out = [s for s in out if s.key == key]
    return sorted(out, key=lambda s: s.saved_at, reverse=True)


def save_named(key: str, name: str, text: str | None = None) -> SavedPrompt:
    """Keep a prompt's text under a name. text defaults to what's in use
    now. Saving again under a name the prompt already has replaces it."""
    _check(key)
    name = name.strip()
    if not name:
        raise ValueError("A save needs a name")
    item = SavedPrompt(id=uuid.uuid4().hex[:10], key=key, name=name,
                       text=current_text(key) if text is None else text, saved_at=time.time())
    data = _load()
    kept = [d for d in data["saved"]
            if not (isinstance(d, dict) and d.get("key") == key and str(d.get("name", "")).strip() == name)]
    if len(kept) >= MAX_SAVES:
        raise ValueError(f"You can keep up to {MAX_SAVES} saved prompts. Delete one first.")
    kept.append(asdict(item))
    data["saved"] = kept
    set_blob(KEY_PROMPT_LIBRARY, data)
    return item


def delete_saved(save_id: str) -> None:
    data = _load()
    kept = [d for d in data["saved"] if not (isinstance(d, dict) and d.get("id") == save_id)]
    if len(kept) == len(data["saved"]):
        raise LookupError(save_id)
    data["saved"] = kept
    set_blob(KEY_PROMPT_LIBRARY, data)


def use_saved(save_id: str) -> prompts.PromptConfig:
    """Put a named save in use for its prompt (recorded as a version)."""
    item = next((s for s in saved() if s.id == save_id), None)
    if item is None:
        raise LookupError(save_id)
    config = prompts.load_config()
    if apply_text(config, item.key, item.text, how=f"saved:{item.name}"):
        prompts.save_config(config)
    return config
