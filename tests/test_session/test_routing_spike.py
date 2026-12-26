from __future__ import annotations

import pytest
from pydantic import BaseModel
from strands import Agent
from strands.types.exceptions import ModelNetworkException

from agent_knots.session.routing_spike import (
    build_failover_router,
    comparable_context_windows,
)
from tests.test_leaner_runs import ScriptedModel


class FailingModel(ScriptedModel):
    def __init__(self, model_id: str = "local-a", *, partial: bool = False, context: int = 8000):
        super().__init__(calls=0, context=context)
        self.config["model_id"] = model_id
        self.partial = partial
        self.attempts = 0

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
        self.attempts += 1
        if self.partial:
            yield {"messageStart": {"role": "assistant"}}
            yield {"contentBlockDelta": {"delta": {"text": "partial "}}}
        raise ModelNetworkException("offline")
        yield {}


def fallback_model(*, context: int | None = 8000) -> ScriptedModel:
    model = ScriptedModel(calls=0, context=context or 8000)
    model.config["model_id"] = "local-b"
    if context is None:
        model.config["context_window_limit"] = None
    return model


def test_failover_switches_but_agent_model_remains_the_primary():
    primary = FailingModel()
    fallback = fallback_model()
    router = build_failover_router([primary, fallback], max_switches=1)
    agent = Agent(model=router, callback_handler=None, retry_strategy=None)

    result = agent("hello")

    assert "All done." in str(result)
    assert primary.attempts == 1
    assert len(fallback.seen) == 1
    assert agent.model is primary
    assert comparable_context_windows([primary, fallback])


@pytest.mark.asyncio
async def test_failover_can_stream_a_partial_answer_then_the_full_replacement():
    primary = FailingModel(partial=True)
    fallback = fallback_model()
    agent = Agent(
        model=build_failover_router([primary, fallback], max_switches=1),
        callback_handler=None,
        retry_strategy=None,
    )

    chunks = [chunk async for chunk in agent.stream_async("hello")]

    streamed = "".join(chunk.get("data", "") for chunk in chunks)
    assert streamed == "partial All done."
    assert "All done." in str(chunks[-1]["result"])


def test_switch_cap_leaves_the_primary_error_to_surface():
    primary = FailingModel()
    fallback = fallback_model()
    agent = Agent(
        model=build_failover_router([primary, fallback], max_switches=0),
        callback_handler=None,
        retry_strategy=None,
    )

    with pytest.raises(ModelNetworkException, match="offline"):
        agent("hello")
    assert fallback.seen == []


def test_context_comparison_rejects_mismatched_and_unknown_windows():
    primary = FailingModel(context=8000)
    assert not comparable_context_windows([primary, fallback_model(context=4000)])
    assert not comparable_context_windows([primary, fallback_model(context=None)])
    with pytest.raises(ValueError, match="at least one fallback"):
        build_failover_router([primary])


@pytest.mark.asyncio
async def test_structured_output_uses_the_primary_and_bypasses_the_router():
    class Output(BaseModel):
        answer: str

    class StructuredModel(ScriptedModel):
        def __init__(self, model_id: str):
            super().__init__(calls=0, context=8000)
            self.config["model_id"] = model_id
            self.structured_calls = 0

        async def structured_output(self, output_model, prompt, system_prompt=None, **kwargs):
            self.structured_calls += 1
            yield {"output": output_model(answer=self.config["model_id"])}

    primary = StructuredModel("primary")
    fallback = StructuredModel("fallback")
    agent = Agent(
        model=build_failover_router([primary, fallback], max_switches=1),
        callback_handler=None,
        retry_strategy=None,
    )

    result = await agent.structured_output_async(Output, "hello")

    assert result.answer == "primary"
    assert primary.structured_calls == 1
    assert fallback.structured_calls == 0
