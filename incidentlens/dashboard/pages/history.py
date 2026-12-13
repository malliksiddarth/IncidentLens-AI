"""Incident history: past investigations, their conclusions, evidence and operator-reviewed outcomes."""

from __future__ import annotations

import json
import time

import pandas as pd
import plotly.express as px
import streamlit as st

from incidentlens.dashboard.common import PLOT_LAYOUT, page_setup
from incidentlens.storage.incidents import IncidentStore

page_setup(
    "Incident history",
    "Every investigation run from the dashboard or CLI (data/incidents.db). Outcomes are entered by an operator after review; "
    "this store never contains fault-injection labels. Benchmark runs are kept separately (see Evaluation).",
    "stored",
)
store = IncidentStore()
rows = store.list(500)
if not rows:
    st.info("No investigations stored yet.")
    st.stop()

df = pd.DataFrame(rows)
df["created"] = pd.to_datetime(df["created_at"], unit="s", utc=True)
f1, f2, f3 = st.columns(3)
cfg = f1.multiselect("Configuration", sorted(df["config"].dropna().unique()))
cat = f2.multiselect("Root-cause category", sorted(df["category"].dropna().unique()))
outc = f3.multiselect("Outcome", sorted(df["outcome"].dropna().unique()))
q = st.text_input("Search summaries", placeholder="keyword")
view = df
if cfg:
    view = view[view["config"].isin(cfg)]
if cat:
    view = view[view["category"].isin(cat)]
if outc:
    view = view[view["outcome"].isin(outc)]
if q:
    view = view[view["summary"].fillna("").str.contains(q, case=False) | view["category"].fillna("").str.contains(q, case=False)]

k = st.columns(5)
k[0].metric("Investigations", len(view))
k[1].metric("Incidents detected", int(view["incident_detected"].sum()))
reviewed = view[view["outcome"] != "unreviewed"]
k[2].metric("Reviewed", len(reviewed))
k[3].metric("Confirmed correct", int((reviewed["outcome"] == "confirmed").sum()))
k[4].metric("Median duration", f"{view['duration_s'].median():.0f} s" if len(view) else "-")

c1, c2 = st.columns(2)
fig = px.histogram(view, x="category", color="config", title="Root causes reported")
fig.update_layout(**PLOT_LAYOUT, height=300, xaxis_title=None)
c1.plotly_chart(fig, width="stretch")
fig = px.scatter(view, x="created", y="duration_s", color="config", hover_data=["category", "model"], title="Investigation duration over time (s)")
fig.update_layout(**PLOT_LAYOUT, height=300, xaxis_title=None)
c2.plotly_chart(fig, width="stretch")

st.dataframe(
    view[["created", "id", "config", "model", "status", "category", "confidence", "duration_s", "outcome", "summary"]],
    hide_index=True, width="stretch", height=320,
    column_config={"created": st.column_config.DatetimeColumn(format="YYYY-MM-DD HH:mm"), "summary": st.column_config.TextColumn(width="large")},
)

st.markdown("#### Review an investigation")
sel = st.selectbox("Investigation", view["id"].tolist(),
                   format_func=lambda i: f"{i} · {df.loc[df['id'] == i, 'category'].iloc[0]} · {time.strftime('%Y-%m-%d %H:%M', time.gmtime(float(df.loc[df['id'] == i, 'created_at'].iloc[0])))}")
if sel:
    res = store.get_result(sel)
    rep = res.get("report") or {}
    a, b = st.columns([1.4, 1])
    with a:
        st.markdown(f"**{rep.get('severity')} · {rep.get('root_cause_category')}** (confidence {rep.get('confidence')})")
        st.write(rep.get("root_cause_summary"))
        st.markdown("**Evidence**")
        for ev in rep.get("evidence", []):
            st.markdown(f"- `{ev.get('source')}` {ev.get('finding')} - _“{ev.get('quote')}”_")
        st.markdown("**Remediation**")
        for r in rep.get("remediation_steps", []):
            st.markdown(f"- {r.get('action')} ({r.get('runbook_citation')}, risk {r.get('risk')})")
    with b:
        st.markdown("**Operator outcome**")
        options = ["unreviewed", "confirmed", "partially_correct", "incorrect", "false_positive"]
        cur = res.get("outcome") or "unreviewed"
        new = st.selectbox("Outcome", options, index=options.index(cur) if cur in options else 0)
        notes = st.text_area("Notes", res.get("outcome_notes") or "")
        if st.button("Save outcome", type="primary"):
            store.set_outcome(sel, new, notes)
            st.toast("Outcome saved")
            st.rerun()
        st.download_button("Download full record", json.dumps(res, indent=2, default=str), file_name=f"{sel}.json")
        st.page_link("pages/investigation.py", label="Open full investigation view", icon=":material/open_in_new:")
