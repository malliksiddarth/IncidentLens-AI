import asyncio
import json

import pytest

from incidentlens.agents.llm import BaseLLM, LLMResponse, UsageTracker, inline_schema, parse_json_lenient, strict_schema
from incidentlens.agents.schemas import InvestigationReport, RunbookQueryPlan


def test_inline_schema_resolves_refs_and_drops_titles():
    s = inline_schema(InvestigationReport.model_json_schema())
    dumped = json.dumps(s)
    assert "$ref" not in dumped and "$defs" not in dumped and '"title"' not in dumped
    assert s["properties"]["evidence"]["items"]["properties"]["quote"]["type"] == "string"


def test_strict_schema_closes_objects_and_requires_all():
    s = strict_schema(InvestigationReport.model_json_schema())
    assert s["additionalProperties"] is False
    assert set(s["required"]) == set(s["properties"])
    item = s["properties"]["remediation_steps"]["items"]
    assert item["additionalProperties"] is False and "maxItems" not in s["properties"]["remediation_steps"]


@pytest.mark.parametrize(
    "text",
    ['{"a": 1}', '```json\n{"a": 1}\n```', 'Sure! Here it is: {"a": 1} hope it helps'],
)
def test_parse_json_lenient(text):
    assert parse_json_lenient(text) == {"a": 1}


class ScriptedLLM(BaseLLM):
    provider = "test"

    def __init__(self, outputs):
        super().__init__("scripted")
        self.outputs = list(outputs)
        self.seen = []

    async def _chat_once(self, system, messages, tools, schema, max_tokens):
        self.seen.append(messages)
        content, truncated = self.outputs.pop(0)
        return LLMResponse(content=content, prompt_tokens=10, completion_tokens=5, truncated=truncated)


def test_structured_repairs_invalid_json():
    good = json.dumps({"search_queries": ["pool timeout"], "components": ["database"]})
    llm = ScriptedLLM([("not json", False), (good, False)])
    plan, resp = asyncio.run(llm.structured("sys", [{"role": "user", "content": "go"}], RunbookQueryPlan))
    assert plan.search_queries == ["pool timeout"]
    assert resp.repaired and resp.prompt_tokens == 20
    assert llm.seen[1][-2]["role"] == "assistant"  # invalid output replayed with the error


def test_structured_truncation_asks_for_shorter_answer_without_replaying():
    good = json.dumps({"search_queries": ["q"], "components": []})
    llm = ScriptedLLM([('{"search_queries": ["q", ', True), (good, False)])
    asyncio.run(llm.structured("sys", [{"role": "user", "content": "go"}], RunbookQueryPlan))
    last = llm.seen[1]
    assert last[-1]["role"] == "user" and "cut off" in last[-1]["content"]
    assert all(m["role"] != "assistant" for m in last)


def test_usage_tracker_totals_and_cost():
    u = UsageTracker()
    u.add("a", "x", LLMResponse(content="", prompt_tokens=1000, completion_tokens=100, duration_s=1.5), "claude-opus-5-5")
    u.add_failure("b", "y", "boom", "claude-opus-5-5")
    t = u.totals("claude-opus-5-5")
    assert t["prompt_tokens"] == 1000 and t["completion_tokens"] == 100 and t["failed_llm_calls"] == 1
    assert t["cost_usd"] == pytest.approx(1000 / 1e6 * 4 + 100 / 1e6 * 20)
    assert UsageTracker().totals("qwen2.5-3b-instruct")["cost_usd"] == 0
