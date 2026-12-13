"""Incident simulator: inject a real fault, drive real traffic, launch an investigation, reset.

This page is the *operator / chaos* control plane. It knows which fault was injected; the
investigation agents do not - they only receive a time window and read telemetry over MCP."""

from __future__ import annotations

import time

import streamlit as st

from incidentlens.agents.investigator import CONFIG_LABELS, CONFIGS
from incidentlens.config import get_settings
from incidentlens.dashboard.common import job_manager, ollama_models, page_setup, start_investigation, start_traffic
from incidentlens.environment.faults import SCENARIOS, FaultInjector
from incidentlens.environment.ground_truth import GroundTruthStore
from incidentlens.environment.traffic import PROFILES

page_setup(
    "Incident simulator",
    "Inject a genuine failure into the running platform, generate customer traffic, then ask the agents to investigate. "
    "The injected label is stored outside the agents' reach and is only used to score them afterwards.",
    "live",
)
s = get_settings()
jm = job_manager()


@st.cache_resource
def injector() -> FaultInjector:
    return FaultInjector()


fi = injector()
gt = GroundTruthStore()
active = gt.get_active()

left, right = st.columns([1.15, 1])

with left:
    st.markdown("#### 1 · Choose and inject a fault")
    scenario = st.selectbox(
        "Scenario",
        list(SCENARIOS),
        format_func=lambda k: f"{SCENARIOS[k].title} - {SCENARIOS[k].description}",
    )
    distractor = st.checkbox("Also ship a harmless config deployment just before the fault (red herring)", value=False)
    c1, c2 = st.columns(2)
    if c1.button("Inject fault", type="primary", disabled=active is not None, width="stretch"):
        with st.spinner(f"Injecting {scenario}..."):
            rec = fi.inject(scenario, seed=int(time.time()) % 10_000, distractor_deploy=distractor)
        st.toast(f"Injected {scenario}", icon=":material/bolt:")
        st.session_state["last_injection"] = rec
        st.rerun()
    if c2.button("Reset environment", width="stretch"):
        with st.spinner("Recovering: restarting components, rolling back config, releasing connections..."):
            res = fi.reset_environment()
        st.session_state["last_reset"] = res
        st.toast("Environment reset", icon=":material/restart_alt:")
        st.rerun()
    if active:
        st.warning(f"Active fault: **{active['scenario']}** since {time.strftime('%H:%M:%S', time.gmtime(active['injected_at']))} UTC "
                   f"({time.time() - active['injected_at']:.0f}s ago). Reset before injecting another.")
    else:
        st.success("No fault active - platform should be at baseline.")
    if "last_reset" in st.session_state:
        st.caption(f"Last reset: {st.session_state['last_reset']}")

    st.markdown("#### 2 · Generate customer traffic")
    t1, t2 = st.columns(2)
    level = t1.radio("Traffic level", list(PROFILES), horizontal=True, index=1, format_func=lambda k: f"{k} ({PROFILES[k]:g} rps)")
    seconds = t2.slider("Duration (s)", 30, 600, 120, step=30)
    tj = jm.active("traffic")
    b1, b2 = st.columns(2)
    if b1.button("Start traffic", disabled=tj is not None, width="stretch"):
        start_traffic(PROFILES[level], seconds)
        st.rerun()
    if b2.button("Stop traffic", disabled=tj is None, width="stretch"):
        tj.cancel.set()
        st.rerun()

with right:
    st.markdown("#### 3 · Start an AI investigation")
    config = st.selectbox("Configuration", list(CONFIGS), index=2, format_func=lambda c: CONFIG_LABELS[c])
    minutes = st.slider("Investigate the last N minutes", 2, 30, 5)
    providers = ["ollama", "anthropic"]
    provider = st.radio("LLM provider", providers, horizontal=True, index=providers.index(s.llm_provider) if s.llm_provider in providers else 0)
    if provider == "ollama":
        models = ollama_models() or [s.ollama_model]
        model = st.selectbox("Local model", models, index=models.index(s.ollama_model) if s.ollama_model in models else 0)
    else:
        import os

        model = st.text_input("Claude model", s.anthropic_model)
        if not os.environ.get("ANTHROPIC_API_KEY"):
            st.info("ANTHROPIC_API_KEY is not set: the Claude provider will fail. Local Ollama is the free default.")
    running = jm.active("investigation")
    if st.button("Start investigation", type="primary", disabled=running is not None, width="stretch"):
        job = start_investigation(config, minutes, provider, model)
        st.session_state["focus_job"] = job.id
        st.toast("Investigation started - follow it on the AI Investigation page", icon=":material/psychology:")
        st.rerun()
    if running:
        st.info(f"Investigation running ({running.elapsed:.0f}s): {running.label}")
        st.page_link("pages/investigation.py", label="Open AI Investigation", icon=":material/arrow_forward:")


@st.fragment(run_every=2)
def jobs_panel():
    st.markdown("#### Background activity")
    jobs = jm.list()[:8]
    if not jobs:
        st.caption("Nothing has run yet in this dashboard session.")
        return
    rows = []
    for j in jobs:
        detail = ""
        if j.kind == "traffic":
            st_ = j.result if not j.running else j.meta.get("stats", {})
            if st_:
                detail = f"{st_.get('requests') or 0} requests · error ratio {st_.get('error_ratio') or 0:.1%} · p95 {st_.get('latency_ms_p95') or 0:.0f} ms"
        elif j.kind == "investigation":
            last = j.events[-1] if j.events else {}
            detail = f"{last.get('agent', '')} {last.get('status', '')} {str(last.get('detail', ''))[:80]}"
            if j.result:
                rep = j.result.get("report") or {}
                detail = f"{rep.get('root_cause_category')} (confidence {rep.get('confidence')})"
        rows.append({"job": j.id, "kind": j.kind, "what": j.label, "status": j.status, "elapsed_s": round(j.elapsed), "detail": j.error or detail})
    st.dataframe(rows, hide_index=True, width="stretch")


jobs_panel()
