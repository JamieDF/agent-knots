import httpx

from agent_knots.health import (
    MistralHealthProbe,
    OpenAIHealthProbe,
    create_health_probe,
)


def test_legacy_mistral_url_selects_mistral_probe():
    probe = create_health_probe("https://api.mistral.ai/openai/v1", "key")
    assert type(probe) is MistralHealthProbe


def test_other_urls_select_openai_probe():
    probe = create_health_probe("https://llm.example/v1", "key")
    assert type(probe) is OpenAIHealthProbe


async def test_mistral_probe_falls_back_to_native_model_list_after_404():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if request.url.path == "/openai/v1/models":
            return httpx.Response(404)
        return httpx.Response(200, json={"data": []})

    probe = MistralHealthProbe("https://api.mistral.ai/openai/v1", "key")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        response = await probe.get_models(client)

    assert response.status_code == 200
    assert calls == [
        "https://api.mistral.ai/openai/v1/models",
        "https://api.mistral.ai/v1/models",
    ]


async def test_mistral_probe_does_not_hide_key_rejection():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(401)

    probe = MistralHealthProbe("https://api.mistral.ai/openai/v1", "key")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        response = await probe.get_models(client)

    assert response.status_code == 401
    assert calls == ["https://api.mistral.ai/openai/v1/models"]
