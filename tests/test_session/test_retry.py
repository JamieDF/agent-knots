from __future__ import annotations

import httpx
import openai
import pytest
from strands import Agent
from strands.retry.model_retry_strategy import AfterModelCallEvent

from agent_knots import runs
from agent_knots.events import EventType
from agent_knots.provider import ProviderConfig
from agent_knots.session.manager import Session, SessionManager
from agent_knots.session.subagents import final_text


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


def make_agent(monkeypatch, handler, settings, *, retry_strategy=None):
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
        retry_strategy=retry_strategy or settings.make_retry_strategy(),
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


def record_retry_waits(monkeypatch):
    waits = []

    async def wait(delay, cancel_signal):
        waits.append(delay)

    monkeypatch.setattr(
        "strands.retry.model_retry_strategy._wait_for_retry_delay", wait,
    )
    return waits


@pytest.mark.asyncio
async def test_connection_failure_is_bounded_and_visible(monkeypatch, tmp_path):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        raise httpx.ConnectError("offline", request=request)

    waits = record_retry_waits(monkeypatch)
    configured = runs.from_dict({
        "retry_attempts": 6,
        "retry_initial_delay_s": 4,
        "retry_max_delay_s": 240,
    })
    runs.save(configured)
    mgr = SessionManager(tmp_path, persist=False)
    session = Session(id="retry")
    mgr._sessions[session.id] = session
    agent, _ = make_agent(
        monkeypatch, handler, configured,
        retry_strategy=mgr._make_retry_strategy(session.id),
    )

    await mgr._run_agent_turn(session, agent, "hello")

    assert calls == 3
    assert waits == [1, 2]
    notices = [
        event for event in session._history
        if event.message.startswith("Model not responding")
    ]
    assert [event.message for event in notices] == [
        "Model not responding. Retrying in 1 second (attempt 2 of 3).",
        "Model not responding. Retrying in 2 seconds (attempt 3 of 3).",
    ]
    assert all(event.type == EventType.STATE_CHANGE for event in notices)
    assert any(event.type == EventType.ERROR for event in session._history)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 500])
async def test_http_retry_notice_is_visible_but_not_part_of_the_reply(
    monkeypatch, tmp_path, status,
):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                status, request=request, json={"error": {"message": "temporary"}},
            )
        return completion(request)

    waits = record_retry_waits(monkeypatch)
    configured = runs.from_dict({
        "retry_attempts": 6,
        "retry_initial_delay_s": 4,
        "retry_max_delay_s": 240,
    })
    runs.save(configured)
    mgr = SessionManager(tmp_path, persist=False)
    session = Session(id="retry")
    mgr._sessions[session.id] = session
    agent, _ = make_agent(
        monkeypatch, handler, configured,
        retry_strategy=mgr._make_retry_strategy(session.id),
    )

    await mgr._run_agent_turn(session, agent, "hello")

    assert calls == 2
    assert waits == [4]
    notices = [
        event for event in session._history
        if event.message.startswith("Model not responding")
    ]
    assert [event.message for event in notices] == [
        "Model not responding. Retrying in 4 seconds (attempt 2 of 6).",
    ]
    assert all(event.type == EventType.STATE_CHANGE for event in notices)
    assert [
        event.message for event in session._history if event.type == EventType.MESSAGE
    ] == ["OK"]
    assert final_text(session) == "OK"
    assert session._last_error == ""


@pytest.mark.asyncio
async def test_retry_notice_rounds_a_fractional_wait_up(monkeypatch, tmp_path):
    configured = runs.from_dict({
        "retry_attempts": 2,
        "retry_initial_delay_s": 0.2821,
        "retry_max_delay_s": 0.2821,
    })
    runs.save(configured)
    mgr = SessionManager(tmp_path, persist=False)
    session = Session(id="retry")
    mgr._sessions[session.id] = session
    strategy = mgr._make_retry_strategy(session.id)
    request = httpx.Request("POST", "http://model.test/v1/chat/completions")
    response = httpx.Response(
        503, request=request, json={"error": {"message": "temporary"}},
    )
    event = AfterModelCallEvent(
        agent=None,
        exception=openai.APIStatusError(
            "temporary", response=response, body=response.json(),
        ),
    )

    decision = await strategy.compute_retry_decision(event)

    assert decision.retry is True
    assert decision.wait == pytest.approx(0.2821)
    assert len(session._history) == 1
    notice = session._history[0]
    assert notice.type == EventType.STATE_CHANGE
    assert notice.message == (
        "Model not responding. Retrying in 1 second (attempt 2 of 2)."
    )
