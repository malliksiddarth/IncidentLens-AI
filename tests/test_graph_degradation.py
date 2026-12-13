"""The LangGraph pipeline with a fake toolbox/retriever and scripted LLMs: no services, no model.

Checks orchestration (fan-out/join, state passing), that every agent degrades gracefully when the
LLM fails, and that a working LLM path produces a validated report."""

import asyncio
import json

from incidentlens.agents.graph import MultiAgentInvestigator
from incidentlens.agents.llm import BaseLLM, LLMError, LLMResponse
from incidentlens.agents.runtime import RunContext
from incidentlens.rag.store import RetrievedChunk

LOGS = {"total_matched": 40, "patterns": [{"service": "shop-api", "level": "ERROR", "pattern": "Timed out acquiring database connection during <s>",
                                           "count": 40, "first_seen": "2026-12-01T11:58:00Z", "example_message": "Timed out acquiring database connection during list_products"}]}


class FakeToolbox:
    server_name = "fake"

    def __init__(self):
        self.calls = []

    async def call(self, name, arguments=None, agent="system", llm_selected=False):
        self.calls.append((agent, name, llm_selected))
        data = {"get_application_logs": LOGS}.get(name, {"metrics": {}, "note": f"{name} data"})
        return {"ok": True, "data": data, "error": None}

    def ollama_tool_specs(self, names):
        return [{"type": "function", "function": {"name": n, "description": n, "parameters": {"type": "object", "properties": {}}}} for n in names]

    def history_dicts(self):
        return [{"agent": a, "tool": n, "ok": True, "llm_selected": s} for a, n, s in self.calls]


class FakeRetriever:
    def __init__(self):
        self.queries = []

    def search(self, q, k=4, components=None, **kw):
        self.queries.append(q)
        return [RetrievedChunk(chunk_id="RB-002::symptoms::0", doc_id="RB-002", title="Pool exhaustion", section="Symptoms", text="QueuePool ...",
                               path="knowledge_base/runbooks/RB-002-db-connection-pool-exhaustion.md", score=0.71, doc_type="runbook",
                               components="database", failure_modes="pool", filtered=False)]


class FailingLLM(BaseLLM):
    provider = "test"

    def __init__(self):
        super().__init__("failing")
        self.s = self.s.model_copy(update={"llm_max_retries": 0})

    async def _chat_once(self, *a, **k):
        raise LLMError("model unavailable")


class ScriptedLLM(BaseLLM):
    """Returns a valid object for whichever schema it is asked for."""

    provider = "test"
    EV = {"source": "logs", "finding": "pool timeouts", "quote": "Timed out acquiring database connection during list_products"}

    def __init__(self):
        super().__init__("scripted")

    async def _chat_once(self, system, messages, tools, schema, max_tokens):
        if schema is None:
            return LLMResponse(content="DONE", tool_calls=[{"id": "c1", "name": tools[0]["function"]["name"], "arguments": {}}] if tools else [])
        props = set(schema.get("properties", {}))
        if "search_queries" in props:
            obj = {"search_queries": ["database connection pool timeout"], "components": ["database"]}
        elif "root_cause_category" in props:
            obj = {"incident_detected": True, "severity": "SEV2", "root_cause_category": "database_connection_pool_exhaustion",
                   "root_cause_summary": "Pool exhausted", "affected_components": ["shop-api"], "confidence": 0.8, "evidence": [self.EV],
                   "alternative_hypotheses": [], "remediation_steps": [], "uncertainty": "-", "timeline": []}
        elif "database_status" in props:
            obj = {"summary": "pool saturated", "incident_signals_present": True, "anomalies": [], "database_status": "up",
                   "service_health": "degraded", "suspected_components": ["shop-api"], "evidence": []}
        else:
            obj = {"summary": "timeouts", "incident_signals_present": True, "anomalies": [], "suspected_components": ["shop-api"], "evidence": [self.EV]}
        return LLMResponse(content=json.dumps(obj), prompt_tokens=50, completion_tokens=20)


def _run(llm):
    ctx = RunContext("inv-test", "2026-12-01T11:55:00Z", "2026-12-01T12:00:00Z", "test", llm, toolbox=FakeToolbox(), retriever=FakeRetriever())
    state = asyncio.run(MultiAgentInvestigator().run(ctx))
    return state, ctx


def test_full_degradation_still_produces_report():
    state, ctx = _run(FailingLLM())
    assert set(state["degraded_agents"]) == {"log_agent", "metrics_agent", "runbook_agent", "root_cause_agent"}
    rep = state["report"]
    assert rep["root_cause_category"] == "unknown" and rep["confidence"] == 0.0 and rep["incident_detected"] is True
    assert rep["evidence"][0]["quote"].startswith("Timed out acquiring")  # deterministic fallback keeps real evidence
    assert state["runbook_findings"]["documents"][0]["doc_id"] == "RB-002"  # retrieval still ran on the findings text
    assert any("fallback" in e for e in ctx.errors)


def test_happy_path_and_llm_selected_tools():
    state, ctx = _run(ScriptedLLM())
    assert state["degraded_agents"] == []
    assert state["report"]["root_cause_category"] == "database_connection_pool_exhaustion"
    selected = [c for c in ctx.toolbox.calls if c[2]]
    assert {a for a, _, _ in selected} == {"log_agent", "metrics_agent"}  # each specialist made an LLM-chosen follow-up call
    agents = [s["agent"] for s in ctx.steps if s["status"] == "completed"]
    assert agents.index("runbook_agent") > max(agents.index("log_agent"), agents.index("metrics_agent"))
    assert agents[-1] == "root_cause_agent"


def test_runbook_agent_searches_with_observed_patterns():
    state, ctx = _run(ScriptedLLM())
    queries = state["runbook_findings"]["queries"]
    assert queries[0].startswith("Timed out acquiring database connection")  # verbatim pattern from get_application_logs
    assert len(queries) >= 2  # plus the LLM-planned queries
    assert ctx.retriever.queries[: len(queries)] == queries


def test_retrieve_runbooks_fuses_rankings_across_queries():
    from incidentlens.agents.graph import retrieve_runbooks

    def chunk(doc, score):
        return RetrievedChunk(chunk_id=f"{doc}::s::0", doc_id=doc, title=doc, section="s", text=doc, path=f"knowledge_base/x/{doc}.md",
                              score=score, doc_type="reference", components="", failure_modes="", filtered=False)

    class R:
        def search(self, q, k=4, components=None, **kw):
            # a generic query scores a broad doc highly; the specific doc is first for the specific query and 2nd otherwise
            return [chunk("RB-007", 0.70), chunk("RB-002", 0.60)] if q == "generic" else [chunk("RB-002", 0.55), chunk("REF-003", 0.50)]

    ctx = RunContext("inv-test", "2026-12-01T11:55:00Z", "2026-12-01T12:00:00Z", "test", ScriptedLLM(), toolbox=FakeToolbox(), retriever=R())
    out = asyncio.run(retrieve_runbooks(ctx, ["specific", "generic", "specific"], None, "runbook_agent"))
    assert out["queries"] == ["specific", "generic"]  # de-duplicated
    assert [d["doc_id"] for d in out["documents"]][0] == "RB-002"  # found by both queries beats the higher raw score
