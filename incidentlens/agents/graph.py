"""LangGraph multi-agent investigation workflow.

    START ──► log_agent ─────┐
      │                      ├──► runbook_agent ──► root_cause_agent ──► END
      └────► metrics_agent ──┘

* Log Analysis Agent: MCP logs + traces, LLM-chosen follow-up tool calls, structured LogFindings.
* Metrics Analysis Agent: MCP metrics + health + DB status, follow-ups, structured MetricFindings.
* Runbook Agent: LLM query planning, RAG retrieval with metadata filters, cited procedures.
* Root Cause Agent: combines findings + deployments + incident history + runbooks into an
  InvestigationReport (Pydantic).

Every node degrades gracefully: tool failures are reported to the LLM as failed observations, and
an LLM failure produces a deterministic fallback finding instead of aborting the investigation.
"""

from __future__ import annotations

import asyncio
import json
import operator
import re
from typing import Annotated, Any, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from incidentlens.agents import prompts
from incidentlens.agents.observations import metric_overview_text
from incidentlens.agents.runtime import RunContext
from incidentlens.agents.schemas import (
    EvidenceItem,
    InvestigationReport,
    LogAnomaly,
    LogFindings,
    MetricFindings,
    RunbookQueryPlan,
)


class InvestigationState(TypedDict, total=False):
    log_findings: dict
    metric_findings: dict
    runbook_findings: dict
    observed_patterns: list[dict]
    report: dict
    degraded_agents: Annotated[list[str], operator.add]


def _ctx(config: RunnableConfig) -> RunContext:
    return config["configurable"]["ctx"]


# ---------------------------------------------------------- shared routine ----
async def run_specialist(
    ctx: RunContext,
    agent: str,
    system: str,
    initial_calls: list[tuple[str, dict]],
    followup_tools: list[str],
    findings_cls,
    task: str,
    render_overrides: dict | None = None,
) -> tuple[Any, list[dict], bool]:
    """Deterministic evidence collection -> LLM-chosen follow-up tool calls -> structured findings."""
    ctx.emit(agent, "started")
    results = await asyncio.gather(*[ctx.call_tool(agent, t, a) for t, a in initial_calls])
    blocks = []
    for (tool, _), (res, rendered) in zip(initial_calls, results):
        if render_overrides and tool in render_overrides and res["ok"]:
            rendered = f"### {tool}\n{render_overrides[tool](res['data'])}"
            ctx.add_observation(agent, tool, rendered)
        blocks.append(rendered)
    raw = [r for r, _ in results]

    n = ctx.llm.s.agent_max_followup_calls
    messages: list[dict] = [
        {"role": "user", "content": f"{ctx.header()}\n\nTool outputs:\n\n" + "\n\n".join(blocks) + "\n\n"
         + prompts.FOLLOWUP_INSTRUCTION.format(n=n)}
    ]
    try:
        if n > 0 and followup_tools and ctx.toolbox is not None:
            specs = ctx.toolbox.ollama_tool_specs(followup_tools)
            resp = await ctx.llm.chat(system, messages, tools=specs, max_tokens=160)
            ctx.usage.add(agent, "tool_selection", resp, ctx.llm.model)
            calls = [c for c in resp.tool_calls if c["name"] in followup_tools][:n]
            if calls:
                messages.append({"role": "assistant", "content": resp.content or "", "tool_calls": calls})
                for c in calls:
                    res, rendered = await ctx.call_tool(agent, c["name"], c["arguments"], llm_selected=True, max_chars=2500)
                    raw.append(res)
                    messages.append({"role": "tool", "tool_call_id": c["id"], "name": c["name"], "content": rendered})
            else:
                messages.append({"role": "assistant", "content": (resp.content or "DONE")[:200]})
        messages.append({"role": "user", "content": task})
        findings, resp2 = await ctx.llm.structured(system, messages, findings_cls, max_tokens=1000)
        ctx.usage.add(agent, "findings", resp2, ctx.llm.model)
        ctx.emit(agent, "completed", findings.summary[:200])
        return findings, raw, False
    except Exception as exc:
        ctx.usage.add_failure(agent, "findings", f"{type(exc).__name__}: {exc}", ctx.llm.model)
        ctx.errors.append(f"{agent}: LLM analysis failed, using fallback: {type(exc).__name__}: {str(exc)[:200]}")
        ctx.emit(agent, "degraded", f"LLM failed ({type(exc).__name__}); deterministic fallback used")
        return None, raw, True


# ------------------------------------------------------------- fallbacks ----
def fallback_log_findings(raw: list[dict]) -> LogFindings:
    patterns = []
    for r in raw:
        if r.get("ok") and isinstance(r.get("data"), dict):
            patterns += r["data"].get("patterns", [])
    errors = [p for p in patterns if p.get("level") in ("ERROR", "CRITICAL")]
    return LogFindings(
        summary="LLM analysis unavailable. " + (
            f"{len(errors)} ERROR/CRITICAL log patterns found; most frequent: {errors[0]['pattern']}" if errors else "No ERROR/CRITICAL log patterns."
        ),
        incident_signals_present=bool(errors),
        anomalies=[
            LogAnomaly(service=p.get("service", "?"), level=p.get("level", "?"), pattern=p.get("pattern", "")[:160],
                       count=int(p.get("count", 0)), first_seen=p.get("first_seen", ""))
            for p in errors[:3]
        ],
        suspected_components=sorted({p.get("service", "?") for p in errors})[:3],
        evidence=[EvidenceItem(source="logs", finding="frequent error pattern", quote=p.get("example_message", "")[:200]) for p in errors[:3]],
    )


def fallback_metric_findings(raw: list[dict]) -> MetricFindings:
    overview = next((r["data"] for r in raw if r.get("ok") and isinstance(r.get("data"), dict) and "metrics" in r["data"]), {})
    anomalous = [k for k, v in overview.get("metrics", {}).items() if isinstance(v, dict) and v.get("first_anomalous_rel")]
    return MetricFindings(
        summary="LLM analysis unavailable. Metrics with detected anomalies: " + (", ".join(anomalous) or "none"),
        incident_signals_present=bool(anomalous),
        anomalies=[],
        database_status="not analysed",
        service_health="not analysed",
        suspected_components=[],
        evidence=[],
    )


# ---------------------------------------------------------------- runbooks ----
_REMEDIATION = re.compile(r"^## Remediation\n(.*?)(?=^## |\Z)", re.S | re.M)


def remediation_section(kb_root, rel_path: str) -> list[str]:
    try:
        text = (kb_root / rel_path).read_text(encoding="utf-8")
    except OSError:
        return []
    m = _REMEDIATION.search(text)
    if not m:
        return []
    steps, cur = [], ""
    for line in m.group(1).splitlines():
        if re.match(r"^\d+\.\s", line):
            if cur:
                steps.append(cur.strip())
            cur = re.sub(r"^\d+\.\s", "", line)
        elif line.strip() and cur:
            cur += " " + line.strip()
    if cur:
        steps.append(cur.strip())
    return [s[:300] for s in steps[:5]]


def pattern_query(patterns: list[dict], limit: int = 3) -> str:
    """Search query made of the verbatim observed log patterns (the strongest retrieval signal)."""
    return "; ".join(f"{p.get('pattern', '')} {p.get('exception_type') or ''}".strip() for p in patterns[:limit] if p.get("pattern"))


async def retrieve_runbooks(ctx: RunContext, queries: list[str], components: list[str] | None, agent: str) -> dict:
    """Run every query, fuse the rankings with reciprocal-rank fusion (k=10), keep at most 2 chunks per document."""
    queries = [q for q in dict.fromkeys(q.strip() for q in queries) if q]
    hits: dict[str, Any] = {}
    fused: dict[str, float] = {}
    for q in queries:
        for rank, h in enumerate(await asyncio.to_thread(ctx.retriever.search, q, 4, components or None)):
            fused[h.chunk_id] = fused.get(h.chunk_id, 0.0) + 1.0 / (10 + rank)
            if h.chunk_id not in hits or hits[h.chunk_id].score < h.score:
                hits[h.chunk_id] = h
    ranked = sorted(hits.values(), key=lambda h: (-fused[h.chunk_id], -h.score))
    docs, per_doc = [], {}
    for h in ranked:
        if per_doc.get(h.doc_id, 0) >= 2:
            continue
        per_doc[h.doc_id] = per_doc.get(h.doc_id, 0) + 1
        docs.append(h)
        if len(docs) >= 5:
            break
    kb_root = ctx.llm.s.knowledge_base_dir.parent
    procedures, seen = [], set()
    for h in docs:
        if h.doc_type == "runbook" and h.doc_id not in seen:
            seen.add(h.doc_id)
            steps = remediation_section(kb_root, h.path)
            if steps:
                procedures.append({"runbook": h.doc_id, "title": h.title, "citation": h.citation, "steps": steps})
        if len(procedures) >= 3:
            break
    doc_dicts = [
        {**h.to_dict(), "excerpt": h.text[:500], "query_components": components or [], "agent": agent} for h in docs
    ]
    ctx.rag_documents.extend(doc_dicts)
    for d in doc_dicts:
        ctx.add_observation(agent, "runbook", d["text"])
    for p in procedures:
        ctx.add_observation(agent, "runbook", f"[{p['runbook']}] remediation: " + " | ".join(p["steps"]))
    return {"queries": queries, "components_filter": components or [], "documents": doc_dicts, "procedures": procedures}


def runbook_context_text(rb: dict, max_chars: int = 1800) -> str:
    parts = []
    for p in rb.get("procedures", []):
        parts.append(f"[{p['runbook']}] {p['title']} — remediation:\n" + "\n".join(f"  {i + 1}. {s}" for i, s in enumerate(p["steps"])))
    for d in rb.get("documents", [])[:3]:
        parts.append(f"[{d['doc_id']}] § {d['section']}: {d['text'][:350]}")
    return "\n".join(parts)[:max_chars]


def fallback_report(ctx: RunContext, log_f: dict, met_f: dict, reason: str) -> InvestigationReport:
    signals = bool(log_f.get("incident_signals_present") or met_f.get("incident_signals_present"))
    ev = [EvidenceItem.model_validate(e) for e in (log_f.get("evidence", []) + met_f.get("evidence", []))[:5]]
    return InvestigationReport(
        incident_detected=signals,
        severity="SEV3" if signals else "none",
        root_cause_category="unknown",
        root_cause_summary=f"Automated root-cause synthesis failed ({reason}). Specialist findings are attached for manual review.",
        affected_components=list({*log_f.get("suspected_components", []), *met_f.get("suspected_components", [])})[:4],
        confidence=0.0,
        evidence=ev,
        alternative_hypotheses=[],
        remediation_steps=[],
        uncertainty="Root cause agent unavailable; no synthesis performed.",
        timeline=[],
    )


# ------------------------------------------------------------------- graph ----
class MultiAgentInvestigator:
    name = "multi_agent"

    def __init__(self) -> None:
        g = StateGraph(InvestigationState)
        g.add_node("log_agent", self.log_agent)
        g.add_node("metrics_agent", self.metrics_agent)
        g.add_node("runbook_agent", self.runbook_agent)
        g.add_node("root_cause_agent", self.root_cause_agent)
        g.add_edge(START, "log_agent")
        g.add_edge(START, "metrics_agent")
        g.add_edge(["log_agent", "metrics_agent"], "runbook_agent")
        g.add_edge("runbook_agent", "root_cause_agent")
        g.add_edge("root_cause_agent", END)
        self.graph = g.compile()

    async def run(self, ctx: RunContext) -> dict:
        return await self.graph.ainvoke({"degraded_agents": []}, config={"configurable": {"ctx": ctx}})

    # --------------------------------------------------------------- nodes ----
    async def log_agent(self, state: InvestigationState, config: RunnableConfig) -> dict:
        ctx = _ctx(config)
        findings, raw, degraded = await run_specialist(
            ctx,
            "log_agent",
            prompts.LOG_AGENT_SYSTEM,
            [("get_application_logs", {"min_level": "WARNING", "limit": 6}), ("get_error_traces", {"limit": 5})],
            ["get_application_logs", "get_error_traces", "get_deployment_history"],
            LogFindings,
            "Now write your log analysis findings as JSON. Focus on exceptions, error patterns, when they started, and "
            "which component they point to. Use at most 3 evidence items with verbatim quotes.",
        )
        if findings is None:
            findings = fallback_log_findings(raw)
        patterns = [p for r in raw if r.get("ok") and isinstance(r.get("data"), dict) for p in r["data"].get("patterns", [])]
        return {
            "log_findings": findings.model_dump(),
            "observed_patterns": [{k: p.get(k) for k in ("pattern", "exception_type", "level", "count")} for p in patterns[:5]],
            "degraded_agents": ["log_agent"] if degraded else [],
        }

    async def metrics_agent(self, state: InvestigationState, config: RunnableConfig) -> dict:
        ctx = _ctx(config)
        findings, raw, degraded = await run_specialist(
            ctx,
            "metrics_agent",
            prompts.METRICS_AGENT_SYSTEM,
            [("query_metrics", {"metric": "overview"}), ("get_service_health", {}), ("get_database_status", {})],
            ["query_metrics", "get_database_status", "get_service_health"],
            MetricFindings,
            "Now write your metrics analysis findings as JSON. Report abnormal metrics with baseline vs current values "
            "and when they became anomalous, the database status and service health. Use at most 3 evidence items with "
            "verbatim quotes.",
            render_overrides={"query_metrics": metric_overview_text},
        )
        if findings is None:
            findings = fallback_metric_findings(raw)
        return {"metric_findings": findings.model_dump(), "degraded_agents": ["metrics_agent"] if degraded else []}

    async def runbook_agent(self, state: InvestigationState, config: RunnableConfig) -> dict:
        ctx = _ctx(config)
        agent = "runbook_agent"
        ctx.emit(agent, "started")
        lf, mf = state.get("log_findings", {}), state.get("metric_findings", {})
        brief = (
            f"Log findings: {lf.get('summary', '')}\nLog anomalies: "
            + "; ".join(f"{a['pattern'][:120]} ({a['service']})" for a in lf.get("anomalies", [])[:3])
            + f"\nMetric findings: {mf.get('summary', '')}\nDatabase: {mf.get('database_status', '')}"
        )
        degraded = False
        try:
            plan, resp = await ctx.llm.structured(
                prompts.RUNBOOK_AGENT_SYSTEM,
                [{"role": "user", "content": brief + "\n\nWrite 1-2 search queries and up to 3 components as JSON."}],
                RunbookQueryPlan,
                max_tokens=150,
            )
            ctx.usage.add(agent, "query_planning", resp, ctx.llm.model)
            queries, components = plan.search_queries, [c.lower() for c in plan.components]
        except Exception as exc:
            ctx.usage.add_failure(agent, "query_planning", str(exc), ctx.llm.model)
            ctx.errors.append(f"{agent}: query planning failed, using findings text as query: {exc}"[:300])
            queries, components, degraded = [lf.get("summary", "") + " " + mf.get("summary", "")], [], True
        known = {"database", "shop-api", "order-worker", "payment-gateway", "configuration", "deployment", "network", "host"}
        components = [c for c in components if c in known] or None
        observed = pattern_query(state.get("observed_patterns") or lf.get("anomalies", []))
        if observed:  # always search with the verbatim observed symptoms too, not only the LLM's paraphrase
            queries = [observed, *queries]
        try:
            rb = await retrieve_runbooks(ctx, queries, components, agent)
        except Exception as exc:
            ctx.errors.append(f"{agent}: retrieval failed: {exc}"[:300])
            rb, degraded = {"queries": queries, "components_filter": components or [], "documents": [], "procedures": []}, True
        ctx.emit(agent, "completed", f"{len(rb['documents'])} chunks, {len(rb['procedures'])} procedures",
                 citations=[d["citation"] for d in rb["documents"]])
        return {"runbook_findings": rb, "degraded_agents": [agent] if degraded else []}

    async def root_cause_agent(self, state: InvestigationState, config: RunnableConfig) -> dict:
        ctx = _ctx(config)
        agent = "root_cause_agent"
        ctx.emit(agent, "started")
        lf, mf, rb = state.get("log_findings", {}), state.get("metric_findings", {}), state.get("runbook_findings", {})
        dep, dep_text = await ctx.call_tool(agent, "get_deployment_history", {}, max_chars=1500)
        sig = " ".join(a.get("pattern", "") for a in lf.get("anomalies", [])[:2]) or lf.get("summary", "")
        hist, hist_text = await ctx.call_tool(agent, "search_incident_history", {"query": sig[:200] or "incident", "limit": 3}, max_chars=1000)

        def strip(f: dict) -> str:
            return json.dumps({k: v for k, v in f.items() if k != "evidence"}, separators=(",", ":"))[:2200] + \
                "\nEvidence: " + json.dumps(f.get("evidence", []), separators=(",", ":"))[:1200]

        content = (
            f"{ctx.header()}\n\n## Log Analysis Agent findings\n{strip(lf)}\n\n## Metrics Analysis Agent findings\n{strip(mf)}"
            f"\n\n## Deployment history\n{dep_text}\n\n## Similar past incidents\n{hist_text}"
            f"\n\n## Retrieved runbooks\n{runbook_context_text(rb)}\n\n"
            "Write the investigation report as JSON: at most 5 evidence items (verbatim quotes from the findings or "
            "tool outputs), at most 2 alternative hypotheses, at most 3 remediation steps and at most 3 timeline events. Keep every text field short."
        )
        degraded = False
        try:
            report, resp = await ctx.llm.structured(prompts.ROOT_CAUSE_SYSTEM, [{"role": "user", "content": content}],
                                                    InvestigationReport, max_tokens=1400)
            ctx.usage.add(agent, "root_cause_report", resp, ctx.llm.model)
            ctx.emit(agent, "completed", f"{report.root_cause_category} (confidence {report.confidence:.2f})")
        except Exception as exc:
            ctx.usage.add_failure(agent, "root_cause_report", str(exc), ctx.llm.model)
            ctx.errors.append(f"{agent}: synthesis failed: {type(exc).__name__}: {str(exc)[:200]}")
            report, degraded = fallback_report(ctx, lf, mf, type(exc).__name__), True
            ctx.emit(agent, "degraded", "fallback report produced")
        return {"report": report.model_dump(), "degraded_agents": [agent] if degraded else []}

