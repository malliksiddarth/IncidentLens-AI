"""Baseline configurations used in the evaluation.

1. ``single_llm_telemetry`` — one LLM call over a telemetry snapshot (logs, metrics, traces) that is
   read directly from the telemetry stores. No MCP, no RAG, no tool calling.
2. ``single_llm_rag_mcp`` — one generalist agent: evidence collection through the MCP server
   (all seven tools), one round of LLM-chosen MCP follow-up calls, RAG runbook retrieval, then a single
   report-writing LLM call.

The third configuration is the LangGraph multi-agent system in ``graph.py``.
"""

from __future__ import annotations

import asyncio

from incidentlens.agents import prompts
from incidentlens.agents.graph import fallback_report, pattern_query, retrieve_runbooks, runbook_context_text
from incidentlens.agents.observations import compact, metric_overview_text
from incidentlens.agents.runtime import RunContext
from incidentlens.agents.schemas import InvestigationReport
from incidentlens.telemetry.readers import LogStore, PrometheusClient, TraceStore, parse_time

REPORT_TASK = (
    "Write the investigation report as JSON: at most 5 evidence items (verbatim quotes from the data), at most 2 "
    "alternative hypotheses, at most 3 remediation steps and at most 3 timeline events. Keep every text field short."
)


async def _final_report(ctx: RunContext, agent: str, messages: list[dict]) -> tuple[dict, bool]:
    try:
        report, resp = await ctx.llm.structured(prompts.SINGLE_AGENT_SYSTEM, messages, InvestigationReport, max_tokens=1400)
        ctx.usage.add(agent, "root_cause_report", resp, ctx.llm.model)
        ctx.emit(agent, "completed", f"{report.root_cause_category} (confidence {report.confidence:.2f})")
        return report.model_dump(), False
    except Exception as exc:
        ctx.usage.add_failure(agent, "root_cause_report", str(exc), ctx.llm.model)
        ctx.errors.append(f"{agent}: report generation failed: {type(exc).__name__}: {str(exc)[:200]}")
        ctx.emit(agent, "degraded", "fallback report produced")
        return fallback_report(ctx, {}, {}, type(exc).__name__).model_dump(), True


class SingleLLMTelemetry:
    name = "single_llm_telemetry"

    async def run(self, ctx: RunContext) -> dict:
        agent = "single_llm"
        ctx.emit(agent, "started", "reading telemetry snapshot directly (no MCP, no RAG)")
        start, end = parse_time(ctx.window_start), parse_time(ctx.window_end)

        def snapshot():
            out = {}
            for name, fn in (
                ("application_logs", lambda: LogStore().summarize(start, end, None, "WARNING", None, limit=6)),
                ("metrics", lambda: PrometheusClient().overview(start, end)),
                ("traces", lambda: TraceStore().error_traces(start, end, None, limit=5)),
            ):
                try:
                    out[name] = {"ok": True, "data": fn()}
                except Exception as exc:
                    out[name] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
            return out

        snap = await asyncio.to_thread(snapshot)
        blocks = []
        for name, res in snap.items():
            if not res["ok"]:
                blocks.append(f"### {name}\nUNAVAILABLE: {res['error']}")
                ctx.errors.append(f"{agent}: {name} unavailable: {res['error']}")
                continue
            text = metric_overview_text(res["data"]) if name == "metrics" else compact(res["data"], 3500)
            blocks.append(f"### {name}\n{text}")
            ctx.add_observation(agent, name, blocks[-1], res["data"])
        messages = [{"role": "user", "content": f"{ctx.header()}\n\nTelemetry:\n\n" + "\n\n".join(blocks) + "\n\n" + REPORT_TASK}]
        report, degraded = await _final_report(ctx, agent, messages)
        return {"report": report, "degraded_agents": [agent] if degraded else []}


class SingleLLMRagMcp:
    name = "single_llm_rag_mcp"
    TOOLS = ["get_application_logs", "query_metrics", "get_service_health", "get_database_status", "get_error_traces",
             "get_deployment_history", "search_incident_history"]

    async def run(self, ctx: RunContext) -> dict:
        agent = "single_agent"
        ctx.emit(agent, "started", "collecting evidence through MCP")
        calls = [
            ("get_application_logs", {"min_level": "WARNING", "limit": 6}),
            ("query_metrics", {"metric": "overview"}),
            ("get_service_health", {}),
            ("get_database_status", {}),
            ("get_error_traces", {"limit": 5}),
            ("get_deployment_history", {}),
        ]
        results = await asyncio.gather(*[ctx.call_tool(agent, t, a, max_chars=2600) for t, a in calls])
        blocks, raw = [], {}
        for (tool, _), (res, rendered) in zip(calls, results):
            raw[tool] = res
            if tool == "query_metrics" and res["ok"]:
                rendered = f"### query_metrics\n{metric_overview_text(res['data'])}"
                ctx.add_observation(agent, tool, rendered)
            blocks.append(rendered)

        # RAG: query built from the observed error patterns (no separate planning agent)
        patterns = (raw.get("get_application_logs", {}).get("data") or {}).get("patterns", []) if raw.get("get_application_logs", {}).get("ok") else []
        query = pattern_query(patterns) or "service healthy no errors"
        hist, hist_text = await ctx.call_tool(agent, "search_incident_history", {"query": query[:200], "limit": 3}, max_chars=800)
        blocks.append(hist_text)
        try:
            rb = await retrieve_runbooks(ctx, [query], None, agent)
            blocks.append("### Retrieved runbooks\n" + runbook_context_text(rb, 1500))
        except Exception as exc:
            ctx.errors.append(f"{agent}: retrieval failed: {exc}"[:300])

        messages = [{"role": "user", "content": f"{ctx.header()}\n\nTool outputs:\n\n" + "\n\n".join(blocks) + "\n\n"
                     + prompts.FOLLOWUP_INSTRUCTION.format(n=ctx.llm.s.agent_max_followup_calls)}]
        try:
            resp = await ctx.llm.chat(prompts.SINGLE_AGENT_SYSTEM, messages, tools=ctx.toolbox.ollama_tool_specs(self.TOOLS), max_tokens=160)
            ctx.usage.add(agent, "tool_selection", resp, ctx.llm.model)
            calls_llm = [c for c in resp.tool_calls if c["name"] in self.TOOLS][: ctx.llm.s.agent_max_followup_calls]
            if calls_llm:
                messages.append({"role": "assistant", "content": resp.content or "", "tool_calls": calls_llm})
                for c in calls_llm:
                    _, rendered = await ctx.call_tool(agent, c["name"], c["arguments"], llm_selected=True, max_chars=2000)
                    messages.append({"role": "tool", "tool_call_id": c["id"], "name": c["name"], "content": rendered})
            else:
                messages.append({"role": "assistant", "content": (resp.content or "DONE")[:200]})
        except Exception as exc:
            ctx.usage.add_failure(agent, "tool_selection", str(exc), ctx.llm.model)
            ctx.errors.append(f"{agent}: tool selection failed: {exc}"[:300])
            messages.append({"role": "assistant", "content": "DONE"})
        messages.append({"role": "user", "content": REPORT_TASK})
        report, degraded = await _final_report(ctx, agent, messages)
        return {"report": report, "degraded_agents": [agent] if degraded else []}
