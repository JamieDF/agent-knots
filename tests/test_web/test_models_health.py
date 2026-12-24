"""Model health probe behind the sidebar's Models block."""

import httpx
import pytest

from agent_knots import settings
from agent_knots.cockpit.web.routes import models


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch):
    monkeypatch.setattr(models, "_cache", {"at": None, "models": []})
    for var in ("AGENT_KNOTS_API_KEY", "AGENT_KNOTS_MODEL", "AGENT_KNOTS_BASE_URL"):
        monkeypatch.delenv(var, raising=False)
    yield
    monkeypatch.setattr(models, "_transport", None)


def _answer(status_by_host: dict[str, int], calls: list[str]):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        status = status_by_host.get(request.url.host)
        if status is None:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(status, json={"data": []})
    return httpx.MockTransport(handler)


def test_model_label_trims_provider_prefix_and_gguf_shards():
    assert models._model_label("openai/qwen3.8-flash") == "qwen3.8-flash"
    assert models._model_label("Qwen3.8-Flash-UD-Q4_K_XL-00001-of-00004.gguf") == "Qwen3.8-Flash-UD-Q4_K_XL"


async def test_no_provider_configured_lists_nothing():
    assert await models.check_models(force=True) == []


async def test_env_provider_reports_online_as_primary(monkeypatch):
    monkeypatch.setenv("AGENT_KNOTS_API_KEY", "sk-test")
    monkeypatch.setenv("AGENT_KNOTS_MODEL", "openai/qwen3.8-flash")
    monkeypatch.setenv("AGENT_KNOTS_BASE_URL", "http://llm.lan:8080/v1")
    calls: list[str] = []
    monkeypatch.setattr(models, "_transport", _answer({"llm.lan": 200}, calls))
    out = await models.check_models(force=True)
    assert out == [{"name": "primary", "host": "llm.lan:8080", "model": "qwen3.8-flash",
                    "is_default": True, "state": "online", "latency_ms": out[0]["latency_ms"]}]
    assert calls == ["http://llm.lan:8080/v1/models"]


async def test_mistral_openai_base_uses_native_model_list(monkeypatch):
    monkeypatch.setenv("AGENT_KNOTS_API_KEY", "sk-test")
    monkeypatch.setenv("AGENT_KNOTS_MODEL", "mistral-5-0-nano")
    monkeypatch.setenv("AGENT_KNOTS_BASE_URL", "https://api.mistral.ai/openai/v1")
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if request.url.path == "/openai/v1/models":
            return httpx.Response(404, json={"message": "no Route matched with those values"})
        return httpx.Response(200, json={"data": []})

    monkeypatch.setattr(models, "_transport", httpx.MockTransport(handler))
    out = await models.check_models(force=True)
    assert out[0]["state"] == "online"
    assert calls == [
        "https://api.mistral.ai/openai/v1/models",
        "https://api.mistral.ai/v1/models",
    ]


async def test_profiles_default_first_with_offline_and_bad_key(monkeypatch):
    s = settings.load()
    s.providers = [
        settings.ProviderProfile(name="secondary", model="deepseek-v4-flash", api_key="k2", base_url="http://pc.lan/v1"),
        settings.ProviderProfile(name="primary", model="qwen3.8-flash", api_key="k1", base_url="http://llm.lan/v1"),
        settings.ProviderProfile(name="cloud", model="m", api_key="bad", base_url="https://api.example.com/v1"),
    ]
    s.default_provider = "primary"
    settings.save(s)
    monkeypatch.setattr(models, "_transport", _answer({"llm.lan": 200, "api.example.com": 401}, []))
    out = await models.check_models(force=True)
    assert [(m["name"], m["state"]) for m in out] == [
        ("primary", "online"), ("secondary", "offline"), ("cloud", "key rejected")]


async def test_first_check_probes_when_monotonic_is_inside_cache_window(monkeypatch):
    monkeypatch.setenv("AGENT_KNOTS_API_KEY", "sk-test")
    monkeypatch.setenv("AGENT_KNOTS_BASE_URL", "http://llm.lan/v1")
    calls: list[str] = []
    monkeypatch.setattr(models, "_transport", _answer({"llm.lan": 200}, calls))
    monkeypatch.setattr(models.time, "monotonic", lambda: 12)

    await models.check_models()

    assert calls == ["http://llm.lan/v1/models"]


async def test_results_are_cached(monkeypatch):
    monkeypatch.setenv("AGENT_KNOTS_API_KEY", "sk-test")
    monkeypatch.setenv("AGENT_KNOTS_BASE_URL", "http://llm.lan/v1")
    calls: list[str] = []
    monkeypatch.setattr(models, "_transport", _answer({"llm.lan": 200}, calls))
    await models.check_models()
    await models.check_models()
    assert len(calls) == 1
    await models.check_models(force=True)
    assert len(calls) == 2
