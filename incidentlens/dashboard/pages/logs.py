"""Live logs: search and filter the structured JSON logs written by the services."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from datetime import time as dtime

import pandas as pd
import plotly.express as px
import streamlit as st

from incidentlens.dashboard.common import PLOT_LAYOUT, page_setup, utcnow
from incidentlens.telemetry.readers import LogStore

page_setup("Live logs", "Structured JSON logs from shop-api and order-worker (data/telemetry/logs/*.jsonl), with OpenTelemetry trace ids.", "live")
store = LogStore()
services = store.services()

f1, f2, f3, f4 = st.columns([1.2, 1, 1.3, 2])
service = f1.selectbox("Service", ["(all)"] + services)
level = f2.selectbox("Minimum severity", ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"], index=1)
mode = f3.radio("Time range", ["Last N minutes", "Absolute (UTC)"], horizontal=True)
search = f4.text_input("Search message / exception", placeholder="e.g. QueuePool, KeyError, payment")

if mode == "Last N minutes":
    c1, c2 = st.columns([3, 1])
    minutes = c1.slider("Minutes", 1, 120, 10)
    follow = c2.toggle("Follow (5 s)", value=False)
    start_end = None
else:
    follow = False
    today = utcnow().date()
    a, b, c, d = st.columns(4)
    d0 = a.date_input("Start date", today)
    t0 = b.time_input("Start time", dtime(max(0, utcnow().hour - 1), 0))
    d1 = c.date_input("End date", today)
    t1 = d.time_input("End time", dtime(23, 59))
    start_end = (datetime.combine(d0, t0, tzinfo=UTC), datetime.combine(d1, t1, tzinfo=UTC))
    minutes = None
limit = st.slider("Max rows shown", 100, 5000, 500, step=100)


@st.fragment(run_every=5 if follow else None)
def table():
    start, end = start_end if start_end else (utcnow() - timedelta(minutes=minutes), utcnow())
    recs = store.query(start, end, service=None if service == "(all)" else service, min_level=level, search=search or None)
    if not recs:
        st.info("No log records match these filters.")
        return
    df = pd.DataFrame(recs)
    df["time"] = pd.to_datetime(df["ts"], utc=True)
    k = st.columns(5)
    k[0].metric("Records", f"{len(df):,}")
    for i, lv in enumerate(["WARNING", "ERROR", "CRITICAL"], 1):
        k[i].metric(lv.title(), int((df["level"] == lv).sum()))
    k[4].metric("Services", df["service"].nunique())
    hist = df.set_index("time").groupby([pd.Grouper(freq="15s"), "level"]).size().reset_index(name="count")
    fig = px.bar(hist, x="time", y="count", color="level", title="Log volume by severity (15 s buckets)",
                 color_discrete_map={"DEBUG": "#475569", "INFO": "#3b82f6", "WARNING": "#f59e0b", "ERROR": "#ef4444", "CRITICAL": "#a855f7"})
    fig.update_layout(**PLOT_LAYOUT, height=240, xaxis_title=None)
    st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})
    cols = [c for c in ["ts", "service", "level", "message", "exc_type", "exc_message", "trace_id", "route", "status", "duration_ms"] if c in df.columns]
    view = df.sort_values("ts", ascending=False).head(limit)[cols]
    st.dataframe(
        view, hide_index=True, width="stretch", height=480,
        column_config={"message": st.column_config.TextColumn(width="large"), "ts": st.column_config.TextColumn("timestamp (UTC)")},
    )
    with st.expander("Inspect a record (full JSON, including stack traces)"):
        idx = st.number_input("Row (0 = newest)", 0, max(0, len(view) - 1), 0)
        st.json(df.sort_values("ts", ascending=False).iloc[int(idx)].dropna().to_dict())
    st.download_button("Download filtered logs (JSONL)", "\n".join(df.drop(columns=["time"]).to_json(orient="records", lines=True).splitlines()),
                       file_name="incidentlens-logs.jsonl")


table()
