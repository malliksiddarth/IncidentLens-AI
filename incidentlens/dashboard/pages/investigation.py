"""AI investigation: live progress of a running investigation, or the full record of a stored one."""

from __future__ import annotations

import json
import time

import pandas as pd
import plotly.express as px
import streamlit as st

from incidentlens.agents.investigator import CONFIG_LABELS
from incidentlens.dashboard.common import PLOT_LAYOUT, badge, job_manager, page_setup
from incidentlens.storage.incidents import IncidentStore

page_setup("AI investigation", "LangGraph agents investigating real telemetry through the MCP server, grounded by runbook RAG.")
jm = job_manager()
store = IncidentStore()

AGENT_ORDER = ["log_agent", "metrics_agent", "runbook_agent", "root_cause_agent", "single_llm", "orchestrator"]
SEV_COLORS = {"SEV1": "#ef4444", "SEV2": "#f97316", "SEV3": "#f59e0b", "none": "#22c55e"}


def render_progress(job) -> None:
    events = job.events
    agents = [a for a in AGENT_ORDER if any(e.get("agent") == a for e in events)] or ["log_agent", "metrics_agent", "runbook_agent", "root_cause_agent"]
    cols = st.columns(max(1, len(agents)))
    for col, a in zip(cols, agents):
        evs = [e for e in events if e.get("agent") == a]
        state = evs[-1]["status"] if evs else "waiting"
        icon = {"completed": ":material/check_circle:", "degraded": ":material/warning:", "failed": ":material/error:",
                "waiting": ":material/hourglass_empty:"}.get(state, ":material/progress_activity:")
        tools = sum(1 for e in evs if e.get("status") == "tool_call")
        col.markdown(f"**{icon} {a}**")
        col.caption(f"{state} · {tools} tool calls")
        if evs and evs[-1].get("detail") and state in ("completed", "degraded"):
            col.caption(str(evs[-1]["detail"])[:160])
    st.progress(min(0.99, sum(1 for e in events if e.get("status") in ("completed", "degraded")) / 4) if job.running else 1.0,
                text=f"{job.status} · {job.elapsed:.0f}s elapsed")
    with st.expander("Event stream", expanded=job.running):
        st.dataframe(
            [{"t+s": round(e["ts"] - job.started, 1), "agent": e.get("agent"), "status": e.get("status"), "detail": str(e.get("detail", ""))[:200]} for e in events],
            hide_index=True, width="stretch", height=260,
        )


def render_result(res: dict, source_note: str) -> None:
    rep = res.get("report") or {}
    badge("live" if source_note == "live" else "stored", f"  {source_note if source_note != 'live' else 'produced just now from live telemetry'}")
    sev = rep.get("severity", "none")
    st.markdown(
        f"<div class='il-card' style='border-left:5px solid {SEV_COLORS.get(sev, '#64748b')}'>"
        f"<h4>{sev} · {rep.get('root_cause_category', 'n/a')} · confidence {rep.get('confidence') or 0:.2f}</h4>"
        f"<div>{rep.get('root_cause_summary', '')}</div>"
        f"<div class='il-kv' style='margin-top:6px'>{CONFIG_LABELS.get(res.get('config'), res.get('config'))} · {res.get('provider')}/{res.get('model')} · "
        f"window {res.get('window_start', '')} -> {res.get('window_end', '')} · status {res.get('status')}</div></div>",
        unsafe_allow_html=True,
    )
    u = res.get("usage", {})
    m = st.columns(6)
    m[0].metric("Duration", f"{res.get('duration_s') or 0:.0f} s")
    m[1].metric("LLM calls", u.get("llm_calls", 0))
    m[2].metric("Tokens", f"{u.get('total_tokens', 0):,}")
    m[3].metric("API cost", f"${u.get('cost_usd') or 0:.4f}")
    m[4].metric("MCP tool calls", len(res.get("tool_calls", [])))
    m[5].metric("Runbook chunks", len(res.get("rag_documents", [])))
    if res.get("degraded_agents"):
        st.warning(f"Degraded agents (deterministic fallback used): {', '.join(res['degraded_agents'])}")
    if res.get("errors"):
        with st.expander(f"Errors ({len(res['errors'])})"):
            for e in res["errors"]:
                st.code(str(e)[:1500])

    t_rep, t_agents, t_tools, t_rag, t_llm, t_raw = st.tabs(["Root-cause report", "Agent findings", "MCP tool calls", "Runbook evidence (RAG)", "LLM calls", "Raw JSON"])
    with t_rep:
        a, b = st.columns([1.3, 1])
        with a:
            st.markdown("**Evidence**")
            for ev in rep.get("evidence", []):
                st.markdown(f"- `{ev.get('source')}` {ev.get('finding')}  \n  <span class='il-kv'>“{ev.get('quote')}”</span>", unsafe_allow_html=True)
            st.markdown("**Remediation (requires human approval where marked)**")
            for i, r in enumerate(rep.get("remediation_steps", []), 1):
                st.markdown(f"{i}. **{r.get('action')}** - {r.get('rationale')}  \n   risk `{r.get('risk')}` · approval {'required' if r.get('requires_approval') else 'not required'} · {r.get('runbook_citation')}")
        with b:
            st.markdown("**Alternative hypotheses**")
            for h in rep.get("alternative_hypotheses", []):
                st.markdown(f"- `{h.get('category')}` - {h.get('explanation')} _(less likely: {h.get('why_less_likely')})_")
            st.markdown("**Uncertainty**")
            st.write(rep.get("uncertainty", ""))
            st.markdown("**Timeline**")
            for t in rep.get("timeline", []):
                st.markdown(f"- `{t.get('time')}` {t.get('event')}")
            st.markdown("**Affected components:** " + ", ".join(rep.get("affected_components", [])))
    with t_agents:
        findings = res.get("agent_findings", {})
        if not findings:
            st.caption("This configuration has no specialist agents (single LLM call).")
        for name, f in findings.items():
            with st.expander(name, expanded=True):
                if isinstance(f, dict):
                    st.write(f.get("summary", ""))
                    if f.get("evidence"):
                        st.dataframe(f["evidence"], hide_index=True, width="stretch")
                    if f.get("anomalies"):
                        st.dataframe(f["anomalies"], hide_index=True, width="stretch")
                    if f.get("documents") or f.get("procedures"):
                        st.json(f, expanded=False)
                else:
                    st.write(f)
    with t_tools:
        calls = res.get("tool_calls", [])
        if calls:
            df = pd.DataFrame(calls)
            show = [c for c in ["agent", "tool", "ok", "llm_selected", "duration_ms", "attempts", "arguments", "error"] if c in df.columns]
            st.dataframe(df[show].astype({"arguments": str}) if "arguments" in show else df[show], hide_index=True, width="stretch")
            fig = px.bar(df, x="duration_ms", y="tool", color="agent", orientation="h", title="MCP call latency (ms)")
            fig.update_layout(**PLOT_LAYOUT, height=300)
            st.plotly_chart(fig, width="stretch")
        else:
            st.caption("No MCP calls (configuration 1 reads telemetry directly).")
    with t_rag:
        for d in res.get("rag_documents", []):
            with st.expander(f"{d.get('citation')} · score {d.get('score')}"):
                st.markdown(d.get("text", "")[:2500])
        if not res.get("rag_documents"):
            st.caption("No retrieval in this configuration.")
    with t_llm:
        if res.get("llm_calls"):
            st.dataframe(res["llm_calls"], hide_index=True, width="stretch")
    with t_raw:
        st.download_button("Download report JSON", json.dumps(res, indent=2, default=str), file_name=f"{res.get('investigation_id', 'report')}.json")
        st.json({k: v for k, v in res.items() if k != "observations"}, expanded=False)


# ---------------------------------------------------------------------------- page ----
jobs = jm.list("investigation")
past = store.list(50)
options = [("job", j.id) for j in jobs] + [("db", p["id"]) for p in past if p["id"] not in {j.result.get("investigation_id") for j in jobs if j.result}]


def label(opt):
    kind, key = opt
    if kind == "job":
        j = jm.jobs[key]
        return f"[started in this dashboard] {j.label} · {j.status}"
    p = next(x for x in past if x["id"] == key)
    return f"{time.strftime('%Y-%m-%d %H:%M', time.gmtime(p['created_at']))} · {p['config']} · {p['category']} · {p['source']}"


if not options:
    st.info("No investigations yet. Start one from the Incident Simulator page, or run `python -m incidentlens.agents.investigator`.")
    st.stop()

default = 0
if st.session_state.get("focus_job"):
    default = next((i for i, o in enumerate(options) if o == ("job", st.session_state["focus_job"])), 0)
choice = st.selectbox("Investigation", options, index=default, format_func=label)


@st.fragment(run_every=2)
def live_job(job_id: str):
    job = jm.jobs[job_id]
    render_progress(job)
    if job.running:
        st.caption("Local CPU inference: an investigation typically takes several minutes. This view refreshes automatically.")
    elif job.error:
        st.error(job.error)
    elif job.result and not st.session_state.get(f"done-{job_id}"):
        st.session_state[f"done-{job_id}"] = True
        st.rerun()


if choice[0] == "job":
    job = jm.jobs[choice[1]]
    if job.running or not job.result:
        live_job(job.id)
    else:
        render_progress(job)
        render_result(job.result, "live")
else:
    rec = store.get_result(choice[1])
    if rec:
        render_result(rec, f"stored investigation from {time.strftime('%Y-%m-%d %H:%M', time.gmtime(rec['created_at']))} UTC")
    else:
        st.error("Investigation not found.")
