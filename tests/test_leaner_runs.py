"""Leaner runs (HarnessTax): output cap, command timeout, tool trimming,
briefs, late compaction and metrics."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import httpx
import openai
import pytest
from strands import Agent, tool
from strands.models.model import Model

from agent_knots import metrics, runs, tool_output
from agent_knots.events import EventType
from agent_knots.sandbox_tools import cap_streams, make_sandboxed_shell, resolve_timeout
from agent_knots.session.context import (
    SUMMARY_PROMPT,
    LateCompaction,
    _shorten_tool_results,
    trim_tools,
)
from agent_knots.session.subagents import compose_brief, latest_user_message

# ── settings ─────────────────────────────────────────────────────────────


def test_run_settings_defaults_and_clamps():
    s = runs.from_dict({
        "tool_output_chars": 5, "command_timeout_s": 99999, "command_timeout_max_s": 600,
        "compact_at_percent": 20, "keep_recent_messages": 1,
        "models": {"openai/qwen": {"context_tokens": 16384, "input_price": "0.5"}, "": {}},
    })
    assert s.tool_output_chars == 1000
    assert s.command_timeout_s == 600  # never over the maximum
    assert s.compact_at_percent == 50
    assert s.keep_recent_messages == 4
    assert list(s.models) == ["qwen"]  # stored without the openai/ prefix
    assert s.model("openai/qwen").context_tokens == 16384
    assert s.model("qwen").input_price == 0.5
    assert runs.from_dict({"tool_output_chars": 0}).tool_output_chars == 0  # 0 = never cut


def test_request_limits_are_opt_in_and_clamped():
    assert runs.RunSettings().request_limits() == {}
    s = runs.from_dict({
        "max_turns": -2,
        "max_total_tokens": 10**12,
        "max_output_tokens": 500,
    })
    assert s.max_turns == 0
    assert s.max_total_tokens == 1_000_000_000
    assert s.request_limits() == {
        "total_tokens": 1_000_000_000,
        "output_tokens": 500,
    }


def test_retry_and_cache_settings_defaults_and_clamps():
    from strands.retry.backoff_strategy import BackoffContext

    default = runs.RunSettings()
    strategy = default.make_retry_strategy()
    assert strategy._max_attempts == 6
    assert strategy._backoff.next_delay(BackoffContext(attempt=1, elapsed=0)) == 4
    assert strategy._backoff.next_delay(BackoffContext(attempt=2, elapsed=0)) == 8
    assert not default.prompt_cache
    assert not default.context_offload
    assert default.failover_provider == ""

    custom = runs.from_dict({
        "retry_attempts": 3,
        "retry_initial_delay_s": 2,
        "retry_max_delay_s": 5,
        "retry_jitter": "full",
        "prompt_cache": True,
        "prompt_cache_retention": "24h",
        "context_offload": True,
        "failover_provider": "secondary",
    })
    strategy = custom.make_retry_strategy()
    assert strategy._max_attempts == 3
    assert 0 <= strategy._backoff.next_delay(BackoffContext(attempt=1, elapsed=0)) <= 2
    assert 0 <= strategy._backoff.next_delay(BackoffContext(attempt=2, elapsed=0)) <= 4
    assert custom.prompt_cache
    assert custom.prompt_cache_retention == "24h"
    assert custom.context_offload
    assert custom.failover_provider == "secondary"

    invalid = runs.from_dict({
        "retry_attempts": 0,
        "retry_initial_delay_s": -1,
        "retry_max_delay_s": -2,
        "retry_jitter": "invalid",
        "prompt_cache_retention": "1h",
    })
    assert invalid.retry_attempts == 1
    assert invalid.retry_initial_delay_s == 0
    assert invalid.retry_max_delay_s == 0
    assert invalid.retry_jitter == "none"
    assert invalid.prompt_cache_retention == ""


def test_configured_retry_strategy_retries_a_transient_failure():
    from strands.types.exceptions import ModelNetworkException

    class FlakyModel(ScriptedModel):
        def __init__(self):
            super().__init__(calls=0, context=8000)
            self.attempts = 0

        async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
            self.attempts += 1
            if self.attempts == 1:
                raise ModelNetworkException("temporary")
            async for event in super().stream(
                messages, tool_specs, system_prompt, **kwargs
            ):
                yield event

    settings = runs.from_dict({
        "retry_attempts": 2,
        "retry_initial_delay_s": 0,
        "retry_max_delay_s": 0,
    })
    model = FlakyModel()
    agent = Agent(
        model=model,
        callback_handler=None,
        retry_strategy=settings.make_retry_strategy(),
    )

    result = agent("hello")

    assert "All done." in str(result)
    assert model.attempts == 2


def test_prompt_cache_maps_to_the_openai_request():
    from agent_knots.provider import ProviderConfig
    from agent_knots.session.manager import SessionManager

    provider = ProviderConfig(model="local-model", api_key="k", base_url="http://llm.lan/v1")
    runs.save(runs.from_dict({"prompt_cache": True, "prompt_cache_retention": "24h"}))
    model = SessionManager._build_model_instance(provider, session_id="session1")

    request = model.format_request([{"role": "user", "content": [{"text": "hi"}]}])

    assert request["prompt_cache_key"] == "agent-knots-session1"
    assert request["prompt_cache_retention"] == "24h"

    runs.save(runs.RunSettings())
    model = SessionManager._build_model_instance(provider, session_id="session1")
    request = model.format_request([{"role": "user", "content": [{"text": "hi"}]}])
    assert "prompt_cache_key" not in request
    assert "prompt_cache_retention" not in request


def test_mistral_prompt_cache_ignores_explicit_retention():
    from agent_knots.provider import ProviderConfig
    from agent_knots.session.manager import SessionManager

    provider = ProviderConfig(
        model="mistral-5-0-nano", api_key="k", base_url="https://api.mistral.ai/v1",
    )
    runs.save(runs.from_dict({"prompt_cache": True, "prompt_cache_retention": "24h"}))
    model = SessionManager._build_model_instance(provider, session_id="session1")

    request = model.format_request([{"role": "user", "content": [{"text": "hi"}]}])

    assert request["prompt_cache_key"] == "agent-knots-session1"
    assert "prompt_cache_retention" not in request


def test_context_tokens_precedence(monkeypatch):
    monkeypatch.setattr(runs, "reported_context", lambda *a, **k: 163840)
    s = runs.from_dict({"default_context_tokens": 32768, "models": {"a": {"context_tokens": 8192}}})
    assert runs.context_tokens("a", "http://x/v1", settings=s) == (8192, "set")
    assert runs.context_tokens("b", "http://x/v1", settings=s) == (163840, "reported")
    monkeypatch.setattr(runs, "reported_context", lambda *a, **k: 0)
    assert runs.context_tokens("b", "http://x/v1", settings=s) == (32768, "default")


def test_reported_context_reads_llama_cpp_models(monkeypatch):
    body = {"data": [{"id": "other"}, {"id": "Qwen-Flash.gguf", "context_length": 163840},
                     {"id": "vllm-model", "max_model_len": 32768}]}
    seen = []

    class R:
        status_code = 200

        def json(self):
            return body

    def get(url, headers, timeout):
        seen.append((url, headers))
        return R()

    monkeypatch.setattr(runs.httpx, "get", get)
    runs._reported.clear()
    assert runs.reported_context("http://box/v1/", "k", "Qwen-Flash.gguf") == 163840
    assert seen[0] == ("http://box/v1/models", {"Authorization": "Bearer k"})
    assert runs.reported_context("http://box/v1", "k", "vllm-model") == 32768
    assert runs.reported_context("http://box/v1", "k", "missing") == 0
    assert runs.reported_context(None, "k", "Qwen-Flash.gguf") == 0


def test_reported_context_uses_mistral_native_fallback_and_max_context_length(monkeypatch):
    seen = []

    class R:
        def __init__(self, status_code, body):
            self.status_code = status_code
            self.body = body

        def json(self):
            return self.body

    def get(url, headers, timeout):
        seen.append(url)
        if url == "https://api.mistral.ai/openai/v1/models":
            return R(404, {})
        return R(200, {"data": [{"id": "mistral-5-0-nano", "max_context_length": 1000000}]})

    monkeypatch.setattr(runs.httpx, "get", get)
    runs._reported.clear()
    settings = runs.from_dict({})
    assert runs.context_tokens(
        "mistral-5-0-nano", "https://api.mistral.ai/openai/v1", "k", settings=settings
    ) == (1000000, "reported")
    assert seen == [
        "https://api.mistral.ai/openai/v1/models",
        "https://api.mistral.ai/v1/models",
    ]


def test_cost_only_with_a_price():
    s = runs.from_dict({"models": {"paid": {"input_price": 1.0, "output_price": 2.0, "cached_price": 0.1}}})
    assert runs.cost_usd("local", 1000, 1000, settings=s) == 0.0
    # 500 uncached at $1/M, 500 cached at $0.1/M, 1000 out at $2/M
    assert runs.cost_usd("paid", 1000, 1000, 500, settings=s) == pytest.approx(0.00255)


# ── tool output cap ──────────────────────────────────────────────────────


def _lines(n: int) -> str:
    return "\n".join(f"line {i:05d} " + "x" * 40 for i in range(1, n + 1))


def test_cap_keeps_start_and_end_and_saves_the_whole():
    text = _lines(2000)
    capped, ref = tool_output.cap(text, 8000, "s1", "shell")
    assert ref and len(capped) < 8600
    assert capped.startswith("line 00001")
    assert capped.rstrip().endswith("line 02000 " + "x" * 40)
    assert f'read_output(ref="{ref}")' in capped
    assert tool_output.path_for("s1", ref).read_text() == text
    assert tool_output.cap("short", 8000, "s1", "shell") == ("short", None)
    assert tool_output.cap(text, 0, "s1", "shell") == (text, None)  # cap off


def test_read_output_pages_and_greps():
    text = _lines(500)
    _, ref = tool_output.cap(text, 2000, "s2", "shell")
    read = tool_output.make_read_output_tool("s2", lambda: 2000)
    page = read(ref=ref, start_line=10, max_lines=5)
    assert page["lines"].splitlines()[0].startswith("10: line 00010")
    assert page["next_line"] == 15 and page["total_lines"] == 500
    hits = read(ref=ref, grep=r"line 0012[0-9]")
    assert hits["matches"] == 10 and "120: line 00120" in hits["lines"]
    assert "error" in read(ref="../../etc/passwd")
    assert "error" in tool_output.make_read_output_tool("other", lambda: 2000)(ref=ref)  # per session


def test_cap_result_lays_json_out_as_lines():
    payload = {"path": "a.py", "content": _lines(400)}
    result = {"toolUseId": "t", "status": "success",
              "content": [{"text": json.dumps(payload)}]}
    capped, ref = tool_output.cap_result(result, 4000, "s3", "read_file")
    assert ref
    text = capped["content"][0]["text"]
    assert text.startswith("path: a.py\ncontent:\nline 00001")
    assert "\\n" not in text  # newlines are real, not escaped
    assert tool_output.path_for("s3", ref).read_text().count("\n") >= 400


def test_cap_streams_splits_budget_and_keeps_tails():
    result = {"stdout": _lines(1000), "stderr": "E" * 50 + "\nTraceback: boom", "exit_code": 1}
    capped = cap_streams(result, 4000, "s4")
    assert len(capped["stdout"]) + len(capped["stderr"]) < 4600
    assert capped["stderr"] == result["stderr"]  # small stderr kept whole
    assert capped["stdout"].rstrip().endswith("x" * 40)
    assert capped["exit_code"] == 1 and capped["full_output_ref"]
    assert cap_streams({"stdout": "ok", "stderr": ""}, 4000, "s4") == {"stdout": "ok", "stderr": ""}


# ── command timeout ─────────────────────────────────────────────────────


def test_resolve_timeout():
    rs = runs.from_dict({"command_timeout_s": 120, "command_timeout_max_s": 1800})
    assert resolve_timeout(0, rs) == (120, "")
    assert resolve_timeout(600, rs) == (600, "")
    t, note = resolve_timeout(99999, rs)
    assert t == 1800 and "maximum" in note


def test_shell_uses_default_timeout_and_allows_longer(tmp_path):
    runs.save(runs.from_dict({"command_timeout_s": 5, "command_timeout_max_s": 60}))
    shell = make_sandboxed_shell(str(tmp_path), session_id="s5")
    runs.save(runs.from_dict({"command_timeout_s": 5, "command_timeout_max_s": 60}))
    started = time.monotonic()
    timed_out = shell(command="sleep 7")
    assert "timed out (5s)" in timed_out["error"] and "timeout_seconds" in timed_out["error"]
    assert time.monotonic() - started < 7
    ok = shell(command="sleep 6; echo done", timeout_seconds=10)
    assert ok["exit_code"] == 0 and "done" in ok["stdout"]


def test_shell_caps_long_output(tmp_path):
    runs.save(runs.from_dict({"tool_output_chars": 2000}))
    shell = make_sandboxed_shell(str(tmp_path), session_id="s6")
    out = shell(command="seq 1 20000")
    assert len(out["stdout"]) < 2600
    assert out["stdout"].startswith("1\n2\n") and out["stdout"].rstrip().endswith("20000")
    assert tool_output.path_for("s6", out["full_output_ref"]).read_text().count("\n") >= 20000


# ── tool lists ───────────────────────────────────────────────────────────


class _T:
    def __init__(self, name):
        self.tool_name = name


def _names(tools):
    return [t.tool_name for t in tools]


def test_trim_tools_by_allowlist_and_for_workers():
    tools = [_T(n) for n in ("shell", "editor", "read_file", "read_task", "create_task",
                             "list_tasks", "calculator", "spawn_agent", "read_output",
                             "search_kb", "run_check", "remember", "add_to_kb")]
    lead = trim_tools(tools, allowed={"read_file", "spawn_agent", "create_task"}, is_child=False)
    assert set(_names(lead)) == {"read_file", "spawn_agent", "create_task", "read_task",
                                 "read_output", "search_kb"}
    worker = trim_tools(tools, allowed=None, is_child=True)
    assert "create_task" not in _names(worker) and "list_tasks" not in _names(worker)
    assert {"shell", "editor", "read_task", "read_output"} <= set(_names(worker))
    assert trim_tools(tools, allowed=None, is_child=False) == tools
    reviewer = trim_tools(tools, allowed={"read_file"}, is_child=False)
    assert not {"run_check", "remember", "add_to_kb"} & set(_names(reviewer))
    explicitly_allowed = trim_tools(tools, allowed={"run_check"}, is_child=False)
    assert "run_check" in _names(explicitly_allowed)


def test_lead_is_not_sent_shell_or_editor():
    from agent_knots.session.lead import LEAD_ALLOWED_TOOLS

    tools = [_T(n) for n in ("shell", "editor", "read_file", "update_task_status", "propose_plan")]
    assert _names(trim_tools(tools, allowed=LEAD_ALLOWED_TOOLS, is_child=False)) == [
        "read_file", "update_task_status", "propose_plan"]


# ── briefs ───────────────────────────────────────────────────────────────


def test_compose_brief_has_every_part_and_the_users_words():
    brief = compose_brief(
        "Add retries to the fetcher.", findings="fetch() is in src/net.py:40",
        rules="Don't add dependencies.", verify="uv run pytest tests/test_net.py",
        user_request="Add retries\nbut no new deps please",
    )
    for part in ("## Goal\nAdd retries", "## What the lead already found\nfetch() is in src/net.py:40",
                 "## Rules for this work\nDon't add dependencies.",
                 "## How to check it\nuv run pytest", "> Add retries\n> but no new deps please",
                 "Keep going until every acceptance criterion is met"):
        assert part in brief
    bare = compose_brief("Just this.")
    assert "## Rules" not in bare and "word for word" not in bare


def test_latest_user_message_skips_subagent_reports():
    from agent_knots.events import Event

    class P:
        _history = [
            Event(type=EventType.USER, session_id="p", message="fix the login bug, keep the API"),
            Event(type=EventType.USER, session_id="p", message="[subagent result] done",
                  data={"source": "subagent"}),
            Event(type=EventType.MESSAGE, session_id="p", message="on it"),
        ]

    assert latest_user_message(P()) == "fix the login bug, keep the API"


# ── compaction ───────────────────────────────────────────────────────────


class ScriptedModel(Model):
    """A model that calls big_tool `calls` times, then finishes. Reports
    input tokens as the conversation's size, like a real server, and
    answers summary requests with a fixed summary."""

    def __init__(self, calls: int, context: int, base: int = 200):
        self.calls = calls
        self.base = base
        self.config = {"model_id": "scripted", "context_window_limit": context}
        self.summaries = 0
        self.seen: list[list[dict]] = []

    def update_config(self, **kw):
        self.config.update(kw)

    def get_config(self):
        return self.config

    async def structured_output(self, *a, **k):
        raise NotImplementedError
        yield  # pragma: no cover

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kw):
        size = sum(len(json.dumps(m)) for m in messages) // 4 + self.base
        summary_request = (system_prompt and SUMMARY_PROMPT in system_prompt) or any(
            SUMMARY_PROMPT in b.get("text", "")
            for m in messages[-1:] for b in m.get("content", [])
        )
        if summary_request:
            self.summaries += 1
            text = "## Task\nRead the files.\n## Done so far\n- read files 1..n\n## Open\n- finish"
            yield {"messageStart": {"role": "assistant"}}
            yield {"contentBlockDelta": {"delta": {"text": text}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "end_turn"}}
            yield {"metadata": {"usage": {"inputTokens": size, "outputTokens": 30, "totalTokens": size + 30},
                                "metrics": {"latencyMs": 1}}}
            return
        self.seen.append(messages)
        # Counted here, not from the messages: compaction removes old ones.
        done = len(self.seen) - 1
        yield {"messageStart": {"role": "assistant"}}
        if done < self.calls:
            yield {"contentBlockStart": {"start": {"toolUse": {"toolUseId": f"t{done}", "name": "big_tool"}}}}
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps({"n": done})}}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "tool_use"}}
        else:
            yield {"contentBlockDelta": {"delta": {"text": "All done."}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "end_turn"}}
        yield {"metadata": {"usage": {"inputTokens": size, "outputTokens": 20, "totalTokens": size + 20},
                            "metrics": {"latencyMs": 1}}}


@tool
def big_tool(n: int) -> str:
    """Return a large output.

    Args:
        n: Which call this is.
    """
    return f"result {n}: " + ("data " * 400)


class _Session:
    id = "cs"
    task_id = ""
    role = ""
    model = "scripted"
    mode = "agent"
    parent_id = "p"
    advisory = False

    def __init__(self):
        self.events = []

    def _broadcast(self, e):
        self.events.append(e)


def _run(calls: int, context: int, at_percent: int | None, keep: int = 6, base: int = 200):
    model = ScriptedModel(calls, context, base)
    session = _Session()
    cm = LateCompaction(session, at_percent=at_percent, keep_recent=keep)
    agent = Agent(model=model, tools=[big_tool], conversation_manager=cm, callback_handler=None)
    result = agent("BRIEF: read every file, and never touch the tests.")
    return agent, model, session, cm, result


def test_no_compaction_while_the_conversation_fits():
    agent, model, session, cm, result = _run(calls=10, context=200_000, at_percent=80)
    assert cm.compactions == 0 and model.summaries == 0
    assert "All done." in str(result)
    assert len(agent.messages) == 1 + 10 * 2 + 1  # nothing dropped (no 40-message window)


def test_late_compaction_keeps_the_brief_and_recent_turns():
    # Each tool result is ~550 tokens; at 80% of 8K it compacts.
    agent, model, session, cm, result = _run(calls=24, context=8_000, at_percent=80)
    assert "All done." in str(result)
    assert cm.compactions >= 1 and model.summaries == cm.compactions
    first = agent.messages[0]
    assert "BRIEF: read every file" in first["content"][0]["text"]  # pinned, word for word
    assert any("## Done so far" in (b.get("text") or "") for m in agent.messages for b in m["content"])
    # Every call the model saw fit in its context, and tool pairs stayed intact.
    for msgs in model.seen:
        assert sum(len(json.dumps(m)) for m in msgs) // 4 < 8_000
        uses = {b["toolUse"]["toolUseId"] for m in msgs for b in m["content"] if "toolUse" in b}
        results = {b["toolResult"]["toolUseId"] for m in msgs for b in m["content"] if "toolResult" in b}
        assert results <= uses
    compacted = [e for e in session.events if e.type == EventType.COMPACTED and "summary" in (e.data or {})]
    assert len(compacted) == cm.compactions
    assert compacted[0].data["summary"].startswith("## Task")


def test_compaction_retries_a_transient_summary_failure(monkeypatch):
    from strands.models.openai import OpenAIModel
    from strands.types.exceptions import ContextWindowOverflowException

    monkeypatch.setattr(
        "agent_knots.session.context.SUMMARY_RETRY_DELAYS_S", (0, 0),
    )
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                503, request=request, json={"error": {"message": "temporary"}},
            )
        return httpx.Response(200, request=request, json={
            "id": "chatcmpl-summary",
            "object": "chat.completion",
            "created": 0,
            "model": "fake-model",
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": "## Task\nRead the files."},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        })

    transport = httpx.MockTransport(handler)
    client = openai.AsyncOpenAI(
        api_key="fake", base_url="http://model.test/v1", max_retries=0,
        http_client=httpx.AsyncClient(transport=transport),
    )
    model = OpenAIModel(client=client, model_id="fake-model")
    model.update_config(stream=False)
    session = _Session()
    cm = LateCompaction(session, at_percent=80, keep_recent=6)
    messages = [
        {"role": "user" if i % 2 == 0 else "assistant",
         "content": [{"text": f"message {i} " + ("detail " * 100)}]}
        for i in range(8)
    ]
    agent = Agent(
        model=model, messages=messages, conversation_manager=cm, callback_handler=None,
    )

    cm.reduce_context(agent, ContextWindowOverflowException("overflow"))

    assert calls == 2
    assert cm.compactions == 1
    assert any(
        "## Task" in block.get("text", "")
        for message in agent.messages for block in message["content"]
    )


def test_no_compaction_on_every_call_when_the_context_is_tight():
    # The fixed prompt takes 6K of a 10K context: compacting can't free
    # much, and must not run before every call.
    agent, model, session, cm, result = _run(calls=20, context=10_000, at_percent=80, base=6000)
    assert "All done." in str(result)
    assert 1 <= cm.compactions <= 7  # 17 without the guard
    assert all(sum(len(json.dumps(m)) for m in msgs) // 4 + 6000 < 10_000 for msgs in model.seen)
    notices = [e for e in session.events if e.type == EventType.COMPACTED and (e.data or {}).get("kind") == "notice"]
    assert len(notices) == 1 and "Settings → Models" in notices[0].message


def test_compaction_off_still_recovers_from_overflow():
    agent, model, session, cm, result = _run(calls=6, context=200_000, at_percent=None)
    assert cm.compactions == 0
    from strands.types.exceptions import ContextWindowOverflowException

    cm.reduce_context(agent, ContextWindowOverflowException("overflow"))
    assert cm.compactions == 1
    assert session.events[-1].data["reactive"] is True


async def test_llama_cpp_overflow_is_recognised():
    import httpx
    import openai
    from strands.models.openai import OpenAIModel
    from strands.types.exceptions import ContextWindowOverflowException

    body = {"error": {"code": 400, "type": "exceed_context_size_error",
                      "message": "the request exceeds the available context size, try increasing it"}}
    transport = httpx.MockTransport(lambda request: httpx.Response(400, json=body))
    client = openai.AsyncOpenAI(api_key="k", base_url="http://llm.lan/v1",
                                http_client=httpx.AsyncClient(transport=transport))
    model = OpenAIModel(client=client, model_id="m")
    with pytest.raises(ContextWindowOverflowException):
        async for _ in model.stream([{"role": "user", "content": [{"text": "hi"}]}]):
            pass


class _SmallModel(ScriptedModel):
    """Refuses any request over `limit` characters of text."""

    def __init__(self, limit: int):
        super().__init__(calls=0, context=200_000)
        self.limit = limit

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kw):
        from strands.types.exceptions import ContextWindowOverflowException

        if sum(len(b.get("text", "")) for m in messages for b in m["content"]) > self.limit:
            raise ContextWindowOverflowException("too long")
        async for event in super().stream(messages, tool_specs, system_prompt, **kw):
            yield event


def _chat(*sizes: int):
    session = _Session()
    history = [
        {"role": "user" if i % 2 == 0 else "assistant", "content": [{"text": "word " * (n // 5)}]}
        for i, n in enumerate(sizes[:-1])
    ]
    agent = Agent(model=_SmallModel(30_000), messages=history, callback_handler=None,
                  conversation_manager=LateCompaction(session, at_percent=80, keep_recent=6))
    result = agent("word " * (sizes[-1] // 5))
    notices = [e for e in session.events if (e.data or {}).get("kind") == "notice"]
    return agent, result, notices


def test_shortening_a_long_message_is_reported():
    agent, result, notices = _chat(200, 200, 50_000)
    assert "All done." in str(result)
    assert len(agent.messages[2]["content"][0]["text"]) < 5_000
    assert len(notices) == 1 and "shortened" in notices[0].message


def test_shortening_is_reported_once_per_overflow():
    # Three long messages: one retry isn't enough to fit.
    agent, result, notices = _chat(200, 200, 40_000, 40_000, 40_000)
    assert "All done." in str(result)
    assert sum("chars removed" in m["content"][0]["text"] for m in agent.messages) == 3
    assert len(notices) == 1


def test_same_count_summary_is_counted_without_shortening_notice():
    from strands.types.exceptions import ContextWindowOverflowException

    session = _Session()
    model = ScriptedModel(calls=0, context=200_000)
    cm = LateCompaction(session, at_percent=80, keep_recent=6)
    messages = [
        {"role": "user" if i % 2 == 0 else "assistant",
         "content": [{"text": f"message {i} " + ("detail " * 100)}]}
        for i in range(8)
    ]
    agent = Agent(model=model, messages=messages, conversation_manager=cm, callback_handler=None)

    cm.reduce_context(agent, ContextWindowOverflowException("overflow"))

    assert len(agent.messages) == 8
    assert model.summaries == 1
    assert cm.compactions == 1
    assert not [e for e in session.events if (e.data or {}).get("kind") == "notice"]
    assert session.events[-1].data["reactive"] is True


def test_summariser_sees_short_tool_results():
    long = {"role": "user", "content": [{"toolResult": {"toolUseId": "a", "status": "success",
                                                         "content": [{"text": "y" * 10000}]}}]}
    short = _shorten_tool_results([long])[0]["content"][0]["toolResult"]["content"][0]["text"]
    assert len(short) < 1700 and "characters cut" in short


# ── metrics ──────────────────────────────────────────────────────────────


def test_metrics_summary_by_role():
    now = time.time()
    metrics.record_model_call(metrics.ModelCall(session_id="a", role="lead", model="m",
                                                input_tokens=1000, output_tokens=100, ms=500), ts=now)
    metrics.record_model_call(metrics.ModelCall(session_id="b", role="worker", model="m",
                                                input_tokens=3000, output_tokens=300, cached_tokens=2000,
                                                ms=900, cost_usd=0.01), ts=now)
    metrics.record_model_call(metrics.ModelCall(session_id="b", role="worker", model="m",
                                                kind="compaction", output_tokens=50, ms=300), ts=now)
    metrics.record_tool_call(metrics.ToolCall(session_id="b", role="worker", tool="shell",
                                              ms=1200, output_chars=9000, cut=True), ts=now)
    s = metrics.summary(now - 60)
    by = {g["key"]: g for g in s["groups"]}
    assert by["worker"]["calls"] == 2 and by["worker"]["compactions"] == 1
    assert by["worker"]["cached_tokens"] == 2000 and by["worker"]["tool_cuts"] == 1
    assert by["lead"]["model_ms"] == 500
    assert s["total"]["input_tokens"] == 4000 and s["total"]["cost_usd"] == pytest.approx(0.01)
    assert s["tools"][0]["tool"] == "shell"
    one = metrics.summary(now - 60, "model", session_id="a")
    assert [g["key"] for g in one["groups"]] == ["m"] and one["total"]["calls"] == 1


def test_role_label():
    class S:
        role = ""
        advisory = False
        parent_id = None
        mode = "assistant"

    s: Any = S()
    assert metrics.role_label(s) == "assistant"
    s.parent_id = "x"
    assert metrics.role_label(s) == "worker"
    s.advisory = True
    assert metrics.role_label(s) == "reviewer"
    s.role = "lead"
    assert metrics.role_label(s) == "lead"


def test_worktree_agents_are_told_where_they_work(tmp_path):
    from agent_knots.project.models import Project
    from agent_knots.session.manager import _working_dir_note
    from agent_knots.storage import project_store

    repo, wt = tmp_path / "repo", tmp_path / "wt"
    repo.mkdir()
    wt.mkdir()
    project_store().create(Project(id="w", name="w", repository=str(repo)))
    note = _working_dir_note(str(wt), "w", "knots/x", advisory=False)
    assert f"Your working directory is {wt} on branch knots/x" in note
    assert f"{repo} is the user's own checkout" in note
    assert _working_dir_note(str(repo), "w", "", advisory=False) == ""  # working in the repo itself
    assert _working_dir_note(str(wt), None, "", advisory=False) == ""


def _capture_hooks():
    from agent_knots.hooks import register_session_hooks

    hooks = {}

    class A:
        def add_hook(self, fn, ev):
            hooks.setdefault(ev.__name__, []).append(fn)

    class S(_Session):
        tokens_used = 0
        cost_usd = 0.0

    register_session_hooks(A(), S())
    return hooks


class _Ev:
    def __init__(self, name, result):
        self.tool_use = {"name": name, "toolUseId": "u1"}
        self.selected_tool = None
        self.result = result


def test_hook_does_not_cut_a_result_the_shell_already_cut(tmp_path):
    runs.save(runs.from_dict({"tool_output_chars": 2000}))
    shell = make_sandboxed_shell(str(tmp_path), session_id="cs")
    out = shell(command="yes x | head -n 5000")  # short lines: quoting adds most
    result = {"toolUseId": "u1", "status": "success", "content": [{"text": json.dumps(out)}]}
    assert len(result["content"][0]["text"]) > 2500  # over 1.25x the cap after JSON quoting
    ev = _Ev("shell_tool", result)
    for fn in _capture_hooks()["AfterToolCallEvent"]:
        fn(ev)
    assert ev.result is result  # untouched: only the shell's own ref exists
    assert len(list((tool_output._session_dir("cs")).iterdir())) == 1


def test_hook_cuts_other_long_results():
    runs.save(runs.from_dict({"tool_output_chars": 2000}))
    result = {"toolUseId": "u1", "status": "success", "content": [{"text": _lines(500)}]}
    ev = _Ev("read_file", result)
    for fn in _capture_hooks()["AfterToolCallEvent"]:
        fn(ev)
    assert ev.result is not result and "read_output(ref=" in ev.result["content"][0]["text"]


def test_calculator_and_think_definitions_are_short():
    import strands_tools.calculator as original

    from agent_knots.tools.defaults import calculator, think

    assert len(json.dumps(calculator.tool_spec)) < len(json.dumps(original.calculator.tool_spec)) / 2
    assert len(json.dumps(think.tool_spec)) < 2000
    assert calculator.tool_spec["inputSchema"] == {  # same parameters, shorter words
        **original.calculator.tool_spec["inputSchema"],
        "json": {**original.calculator.tool_spec["inputSchema"]["json"],
                 "properties": calculator.tool_spec["inputSchema"]["json"]["properties"]},
    }
    assert set(calculator.tool_spec["inputSchema"]["json"]["properties"]) == set(
        original.calculator.tool_spec["inputSchema"]["json"]["properties"])
    assert calculator(expression="6*7")["content"][0]["text"] == "Result: 42"


def test_context_spike_archives_the_original_tool_result(tmp_path):
    from agent_knots.session.context_spike import build_context_manager

    manager = build_context_manager(tmp_path, tool_result_tokens=100)
    model = ScriptedModel(calls=1, context=200_000)
    agent = Agent(
        model=model, tools=[big_tool], context_manager=manager, callback_handler=None,
    )

    result = agent("BRIEF: keep this brief.")

    assert "All done." in str(result)
    assert "BRIEF: keep this brief." in agent.messages[0]["content"][0]["text"]
    offloaded = [
        item
        for message in agent.messages
        for block in message["content"]
        for item in block.get("toolResult", {}).get("content", [])
        if "offloaded" in item
    ]
    assert len(offloaded) == 1
    ref = offloaded[0]["offloaded"]["ref"]
    keys = asyncio.run(manager.archive.keys_of(ref))
    original = asyncio.run(manager.archive.retrieve(keys[0]))
    assert original["text"].startswith("result 0:")
    assert len(original["text"]) > len(offloaded[0]["text"])
    assert manager.archive_is_durable


def test_context_spike_summarizes_late_and_preserves_the_brief(tmp_path):
    from agent_knots.session.context_spike import build_context_manager

    manager = build_context_manager(
        tmp_path, tool_result_tokens=100_000, compact_at_percent=80, keep_recent=6,
    )
    model = ScriptedModel(calls=24, context=8_000)
    agent = Agent(
        model=model, tools=[big_tool], context_manager=manager, callback_handler=None,
    )

    result = agent("BRIEF: read every file, and never touch the tests.")

    assert "All done." in str(result)
    assert model.summaries >= 1
    assert "BRIEF: read every file" in agent.messages[0]["content"][0]["text"]
    summaries = [
        block
        for message in agent.messages
        for block in message["content"]
        if block.get("offloaded", {}).get("method") == "summarize"
    ]
    assert summaries
    assert "## Done so far" in summaries[0]["text"]
    ref = summaries[0]["offloaded"]["ref"]
    keys = asyncio.run(manager.archive.keys_of(ref))
    archived = asyncio.run(manager.archive.retrieve(keys[0]))
    assert isinstance(archived, list) and archived
