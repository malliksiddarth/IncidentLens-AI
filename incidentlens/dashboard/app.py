"""IncidentLens AI dashboard.

    streamlit run incidentlens/dashboard/app.py
"""

from __future__ import annotations

from pathlib import Path

import streamlit as st

st.set_page_config(page_title="IncidentLens AI", page_icon=":material/troubleshoot:", layout="wide", initial_sidebar_state="expanded")

PAGES = Path(__file__).parent / "pages"

nav = st.navigation(
    {
        "Operations": [
            st.Page(PAGES / "overview.py", title="Overview", icon=":material/monitoring:", default=True),
            st.Page(PAGES / "simulator.py", title="Incident Simulator", icon=":material/bolt:"),
            st.Page(PAGES / "investigation.py", title="AI Investigation", icon=":material/psychology:"),
            st.Page(PAGES / "logs.py", title="Live Logs", icon=":material/receipt_long:"),
        ],
        "Analysis": [
            st.Page(PAGES / "history.py", title="Incident History", icon=":material/history:"),
            st.Page(PAGES / "evaluation.py", title="Evaluation", icon=":material/insights:"),
        ],
    }
)

with st.sidebar:
    st.markdown("### IncidentLens AI")
    st.caption("Multi-agent production incident investigator - locally tested production-like prototype.")
    from incidentlens.config import get_settings
    from incidentlens.dashboard.common import job_manager

    s = get_settings()
    st.caption(f"LLM: `{s.llm_provider}` / `{s.ollama_model if s.llm_provider == 'ollama' else s.anthropic_model}`")
    running = [j for j in job_manager().list() if j.running]
    if running:
        st.markdown("**Background jobs**")
        for j in running:
            st.caption(f"{j.kind}: {j.label} ({j.elapsed:.0f}s)")

nav.run()
