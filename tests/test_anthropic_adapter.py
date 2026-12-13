"""The optional Claude provider, exercised against a fake client (no API key or network needed)."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from incidentlens.agents.llm import AnthropicLLM, LLMRefusal
from incidentlens.agents.schemas import RunbookQueryPlan


class FakeMessages:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.responses.pop(0)


def _client(*responses):
    msgs = FakeMessages(responses)
    return SimpleNamespace(beta=SimpleNamespace(messages=msgs)), msgs


def _resp(blocks, stop="end_turn"):
    return SimpleNamespace(content=blocks, stop_reason=stop, usage=SimpleNamespace(input_tokens=100, output_tokens=20))


def test_structured_output_request_shape():
    client, msgs = _client(_resp([SimpleNamespace(type="text", text=json.dumps({"search_queries": ["pool"], "components": []}))]))
    llm = AnthropicLLM("claude-opus-5-5", client=client)
    plan, resp = asyncio.run(llm.structured("system prompt", [{"role": "user", "content": "hi"}], RunbookQueryPlan, max_tokens=200))
    assert plan.search_queries == ["pool"] and resp.prompt_tokens == 100
    kw = msgs.calls[0]
    assert kw["model"] == "claude-opus-5-5" and kw["system"] == "system prompt"
    assert kw["max_tokens"] >= 4000
    fmt = kw["output_config"]["format"]
    assert fmt["type"] == "json_schema" and fmt["schema"]["additionalProperties"] is False
    assert "temperature" not in kw and "thinking" not in kw
    assert kw["fallbacks"] == "default" and AnthropicLLM.FALLBACK_BETA in kw["betas"]


def test_tool_history_conversion_and_tool_choice():
    client, msgs = _client(_resp([SimpleNamespace(type="text", text='{"search_queries": ["x"], "components": []}')]))
    llm = AnthropicLLM("claude-opus-5-5", client=client)
    history = [
        {"role": "user", "content": "investigate"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "t1", "name": "query_metrics", "arguments": {"metric": "error_rate"}},
            {"id": "t2", "name": "get_service_health", "arguments": {}}]},
        {"role": "tool", "tool_call_id": "t1", "name": "query_metrics", "content": "{...}"},
        {"role": "tool", "tool_call_id": "t2", "name": "get_service_health", "content": "{...}"},
        {"role": "user", "content": "now answer"},
    ]
    tools = [{"type": "function", "function": {"name": "query_metrics", "description": "d", "parameters": {"type": "object", "properties": {}}}}]
    asyncio.run(llm.structured("s", history, RunbookQueryPlan, tools=tools))
    kw = msgs.calls[0]
    conv = kw["messages"]
    assert [b["type"] for b in conv[1]["content"]] == ["tool_use", "tool_use"]
    assert conv[2]["role"] == "user" and [b["tool_use_id"] for b in conv[2]["content"]] == ["t1", "t2"]
    assert kw["tool_choice"] == {"type": "none"}  # never a forced tool_choice
    assert kw["tools"][0]["input_schema"] == {"type": "object", "properties": {}}


def test_tool_use_blocks_are_parsed():
    client, _ = _client(_resp([SimpleNamespace(type="thinking", thinking=""),
                               SimpleNamespace(type="tool_use", id="tu_1", name="get_database_status", input={})], stop="tool_use"))
    llm = AnthropicLLM("claude-opus-5-5", client=client)
    resp = asyncio.run(llm.chat("s", [{"role": "user", "content": "x"}], tools=[]))
    assert resp.tool_calls == [{"id": "tu_1", "name": "get_database_status", "arguments": {}}]


def test_refusal_is_not_retried():
    client, msgs = _client(_resp([], stop="refusal"), _resp([], stop="refusal"))
    llm = AnthropicLLM("claude-opus-5-5", client=client)
    with pytest.raises(LLMRefusal):
        asyncio.run(llm.chat("s", [{"role": "user", "content": "x"}]))
    assert len(msgs.calls) == 1


def test_max_tokens_marks_truncation():
    client, _ = _client(_resp([SimpleNamespace(type="text", text='{"a":')], stop="max_tokens"))
    resp = asyncio.run(AnthropicLLM("claude-opus-5-5", client=client).chat("s", [{"role": "user", "content": "x"}]))
    assert resp.truncated
