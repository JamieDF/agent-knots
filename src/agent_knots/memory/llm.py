"""The curator's chat model: one OpenAI-style /chat/completions call that
must come back as JSON.

The model is a provider from Settings → Models (the main default unless
Settings → Memory picks another), called through plain httpx rather than
a Strands agent: the curator needs one reply, not a conversation, and
plain HTTP is easy to fake in tests.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx

from agent_knots.memory.models import ModelError, ProbeResult
from agent_knots.provider import (
    ProviderConfig,
    extract_message_text,
    resolve_provider,
    resolve_provider_profile,
)

# Tests swap in an httpx.MockTransport; None means real network.
_transport: httpx.BaseTransport | None = None
TIMEOUT = 120.0
DEFAULT_BASE = "https://api.openai.com/v1"
# Thinking models (Qwen3, DeepSeek R1, MiniMax M2) spend completion tokens
# on reasoning before the answer, and servers count those against
# max_tokens. Callers size max_tokens for the JSON answer alone; this much
# is added on top so the thinking doesn't eat the answer. Models that don't
# think just stop early, so it costs nothing.
REASONING_ALLOWANCE = 6000


def provider_for(name: str) -> ProviderConfig | None:
    """Support model for memory curation, task summaries, and knowledge
    summaries: explicit override → Settings → Runs Helper model
    (`compaction_provider`) → main default provider."""
    if name:
        p = resolve_provider_profile(name)
        if p is not None:
            return p
    from agent_knots import runs

    helper = runs.load().compaction_provider
    if helper:
        p = resolve_provider_profile(helper)
        if p is not None and p.is_configured:
            return p
    p = resolve_provider()
    return p if p.is_configured else None


def _parse(text: str) -> dict[str, Any]:
    """The JSON object in a reply, tolerating code fences, a thinking
    block, or a sentence before it."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        out = json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise ModelError("The curator model didn't reply with JSON") from None
        try:
            out = json.loads(text[start:end + 1])
        except ValueError as exc:
            raise ModelError("The curator model's JSON didn't parse") from exc
    if not isinstance(out, dict):
        raise ModelError("The curator model replied with JSON that isn't an object")
    return out


def chat_json(provider: ProviderConfig, system: str, user: str, *, max_tokens: int = 2000) -> dict[str, Any]:
    """Ask for a JSON object, retrying without generation options the
    server refuses (the prompt asks for JSON either way)."""
    base = (provider.base_url or DEFAULT_BASE).rstrip("/")
    headers = {"Authorization": f"Bearer {provider.api_key}"} if provider.api_key else {}
    body: dict[str, Any] = {
        "model": provider.model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": 0,
        "max_tokens": max_tokens + REASONING_ALLOWANCE,
        "response_format": {"type": "json_object"},
    }
    try:
        with httpx.Client(timeout=TIMEOUT, transport=_transport) as client:
            r = client.post(f"{base}/chat/completions", json=body, headers=headers)
            for _ in range(2):
                if r.status_code not in (400, 422):
                    break
                option = next(
                    (
                        name
                        for name in ("temperature", "response_format")
                        if name in body and name in r.text
                    ),
                    None,
                )
                if option is None:
                    break
                body.pop(option)
                r = client.post(f"{base}/chat/completions", json=body, headers=headers)
            r.raise_for_status()
            choice = r.json()["choices"][0]
            content = extract_message_text(choice["message"].get("content"))
    except httpx.HTTPStatusError as exc:
        raise ModelError(f"The curator model returned {exc.response.status_code}: "
                         f"{exc.response.text[:200]}") from exc
    except (httpx.HTTPError, OSError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise ModelError(f"Couldn't reach the curator model: {exc}") from exc
    if not content.strip() and choice.get("finish_reason") == "length":
        raise ModelError("The curator model ran out of tokens before it answered "
                         "(it spent them all thinking)")
    return _parse(content)


def probe(provider_name: str) -> ProbeResult:
    """Settings → Memory's Test button for the curator."""
    p = provider_for(provider_name)
    if p is None:
        return ProbeResult(False, 0, "No model is set up. Add one in Settings → Models.")
    start = time.monotonic()
    try:
        out = chat_json(p, 'Reply with the JSON object {"ok": true} and nothing else.', "Test", max_tokens=20)
    except ModelError as exc:
        return ProbeResult(False, int((time.monotonic() - start) * 1000), str(exc))
    ms = int((time.monotonic() - start) * 1000)
    if out.get("ok") is not True:
        return ProbeResult(False, ms, f"{p.model} replied, but not with the JSON asked for")
    return ProbeResult(True, ms, f"{p.model} replies with JSON")
