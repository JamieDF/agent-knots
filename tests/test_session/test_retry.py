from __future__ import annotations

import httpx
import openai
import pytest
from strands import Agent

from agent_knots import runs
from agent_knots.provider import ProviderConfig
from agent_knots.session.manager import SessionManager


def completion(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, request=request, json={
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 0,
        "model": "fake-model",
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": "OK"},
            "finish_reason": "stop",
        }],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    })


def make_agent(monkeypatch, handler, settings):
    transport = httpx.MockTransport(handler)
    real_client = openai.AsyncOpenAI
    clients = []

    def client_factory(**kwargs):
        clients.append(kwargs)
        return real_client(
            **kwargs,
            http_client=httpx.AsyncClient(transport=transport),
        )

    monkeypatch.setattr(openai, "AsyncOpenAI", client_factory)
    runs.save(settings)
    model = SessionManager._build_model_instance(ProviderConfig(
        model="fake-model", api_key="fake", base_url="http://model.test/v1",
    ))
    model.update_config(stream=False)
    agent = Agent(
        model=model,
        callback_handler=None,
        retry_strategy=settings.make_retry_strategy(),
    )
    return agent, clients


def settings(attempts: int):
    return runs.from_dict({
        "retry_attempts": attempts,
        "retry_initial_delay_s": 0,
        "retry_max_delay_s": 0,
    })


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [408, 409, 429, 500, 503])
async def test_transient_status_retries_within_the_configured_budget(monkeypatch, status):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                status, request=request, json={"error": {"message": "temporary"}},
            )
        return completion(request)

    agent, clients = make_agent(monkeypatch, handler, settings(2))
    result = await agent.invoke_async("hello")

    assert str(result).strip() == "OK"
    assert calls == 2
    assert len(clients) == 2
    assert all(client["max_retries"] == 0 for client in clients)


@pytest.mark.asyncio
@pytest.mark.parametrize("attempts", [1, 2, 6])
async def test_attempts_are_the_total_request_budget(monkeypatch, attempts):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(
            500, request=request, json={"error": {"message": "broken"}},
        )

    agent, clients = make_agent(monkeypatch, handler, settings(attempts))
    with pytest.raises(openai.APIStatusError):
        await agent.invoke_async("hello")

    assert calls == attempts
    assert len(clients) == attempts
    assert all(client["max_retries"] == 0 for client in clients)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 401, 403])
async def test_permanent_status_is_not_retried(monkeypatch, status):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(
            status, request=request, json={"error": {"message": "no"}},
        )

    agent, _ = make_agent(monkeypatch, handler, settings(6))
    with pytest.raises(openai.APIStatusError):
        await agent.invoke_async("hello")

    assert calls == 1


@pytest.mark.asyncio
async def test_connection_failure_uses_the_same_budget(monkeypatch):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("offline", request=request)
        return completion(request)

    agent, clients = make_agent(monkeypatch, handler, settings(2))
    result = await agent.invoke_async("hello")

    assert str(result).strip() == "OK"
    assert calls == 2
    assert len(clients) == 2
    assert all(client["max_retries"] == 0 for client in clients)
