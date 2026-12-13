"""Investigation entrypoint shared by the CLI, the dashboard and the evaluation harness.

CLI::

    python -m incidentlens.agents.investigator --minutes 10
    python -m incidentlens.agents.investigator --config single_llm_rag_mcp --provider anthropic
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from incidentlens.agents.baselines import SingleLLMRagMcp, SingleLLMTelemetry
from incidentlens.agents.graph import MultiAgentInvestigator
from incidentlens.agents.llm import BaseLLM, make_llm
from incidentlens.agents.mcp_client import MCPToolbox
from incidentlens.agents.runtime import RunContext
from incidentlens.storage.incidents import IncidentStore
from incidentlens.telemetry.readers import to_iso

CONFIGS = {
    "single_llm_telemetry": SingleLLMTelemetry,
    "single_llm_rag_mcp": SingleLLMRagMcp,
    "multi_agent": MultiAgentInvestigator,
}
CONFIG_LABELS = {
    "single_llm_telemetry": "1. Single LLM + telemetry",
    "single_llm_rag_mcp": "2. Single LLM + RAG + MCP",
    "multi_agent": "3. Multi-agent + RAG + MCP",
}
DEFAULT_TRIGGER = "On-call engineer requested an investigation of the shop platform for this time window."

_retriever = None


def get_retriever():
    global _retriever
    if _retriever is None:
        from incidentlens.rag.store import RunbookRetriever

        _retriever = RunbookRetriever()
        _retriever.ensure_index()
    return _retriever


async def investigate(
    config: str = "multi_agent",
    window_start: str | None = None,
    window_end: str | None = None,
    minutes: float = 10,
    trigger: str = DEFAULT_TRIGGER,
    llm: BaseLLM | None = None,
    provider: str | None = None,
    model: str | None = None,
    incident_db: Path | None = None,
    progress_cb: Callable[[dict], None] | None = None,
    save: bool = True,
    source: str = "cli",
    timeout_s: float = 1500,
) -> dict[str, Any]:
    if config not in CONFIGS:
        raise ValueError(f"unknown config {config}; choose from {list(CONFIGS)}")
    end = datetime.fromisoformat(window_end.replace("Z", "+00:00")) if window_end else datetime.now(UTC)
    start = datetime.fromisoformat(window_start.replace("Z", "+00:00")) if window_start else end - timedelta(minutes=minutes)
    llm = llm or make_llm(provider, model)
    inv_id = f"inv-{uuid.uuid4().hex[:10]}"
    ctx = RunContext(
        investigation_id=inv_id,
        window_start=to_iso(start),
        window_end=to_iso(end),
        trigger=trigger,
        llm=llm,
        retriever=None,
        progress_cb=progress_cb,
    )
    t0, started_at = time.perf_counter(), time.time()
    status, state, mcp_server = "completed", {}, None
    runner = CONFIGS[config]()
    try:
        if config != "single_llm_telemetry":
            ctx.retriever = await asyncio.to_thread(get_retriever)
            env = {"IL_INCIDENT_DB": str(incident_db)} if incident_db else None
            async with MCPToolbox(ctx.window_start, ctx.window_end, env=env) as tb:
                ctx.toolbox = tb
                mcp_server = tb.server_name
                state = await asyncio.wait_for(runner.run(ctx), timeout=timeout_s)
        else:
            state = await asyncio.wait_for(runner.run(ctx), timeout=timeout_s)
    except Exception as exc:
        status = "failed"
        ctx.errors.append(f"investigation aborted: {type(exc).__name__}: {str(exc)[:300]}")
        ctx.emit("orchestrator", "failed", str(exc)[:200])
    degraded = state.get("degraded_agents") or []
    if status == "completed" and degraded:
        status = "degraded"
    result = {
        "investigation_id": inv_id,
        "config": config,
        "config_label": CONFIG_LABELS[config],
        "provider": llm.provider,
        "model": llm.model,
        "mcp_server": mcp_server,
        "window_start": ctx.window_start,
        "window_end": ctx.window_end,
        "trigger": trigger,
        "started_at": started_at,
        "duration_s": round(time.perf_counter() - t0, 2),
        "status": status,
        "degraded_agents": degraded,
        "report": state.get("report"),
        "agent_findings": {k: state.get(k) for k in ("log_findings", "metric_findings", "runbook_findings") if state.get(k)},
        "tool_calls": ctx.toolbox.history_dicts() if ctx.toolbox else [],
        "rag_documents": ctx.rag_documents,
        "steps": ctx.steps,
        "llm_calls": ctx.usage.calls,
        "usage": ctx.usage.totals(llm.model),
        "observations": ctx.observations,
        "errors": ctx.errors,
    }
    if save:
        IncidentStore(incident_db).save(result, source=source)
    return result


def main() -> None:
    ap = argparse.ArgumentParser(description="Run an AI incident investigation")
    ap.add_argument("--config", default="multi_agent", choices=list(CONFIGS))
    ap.add_argument("--minutes", type=float, default=10)
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--provider")
    ap.add_argument("--model")
    ap.add_argument("--no-save", action="store_true")
    a = ap.parse_args()

    def show(ev):
        print(f"[{time.strftime('%H:%M:%S')}] {ev['agent']:<18} {ev['status']:<10} {ev.get('detail', '')}", flush=True)

    res = asyncio.run(
        investigate(a.config, a.start, a.end, a.minutes, provider=a.provider, model=a.model, progress_cb=show, save=not a.no_save)
    )
    print(json.dumps({k: res[k] for k in ("investigation_id", "status", "duration_s", "usage", "errors")}, indent=2))
    print(json.dumps(res["report"], indent=2))


if __name__ == "__main__":
    main()
