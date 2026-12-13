"""Evaluation dashboard: historical benchmark results (results/) and live statistics from this installation."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from incidentlens.agents.investigator import CONFIG_LABELS
from incidentlens.config import get_settings
from incidentlens.dashboard.common import PLOT_LAYOUT, badge, page_setup
from incidentlens.storage.incidents import IncidentStore

page_setup("Evaluation", "How well do the three configurations find the injected root cause? Every number on this page was measured; none are estimates.")
s = get_settings()
res_dir = s.results_dir
summary_path = res_dir / "benchmark_summary.json"
runs_path = res_dir / "benchmark_runs.csv"
rag_path = res_dir / "rag_benchmark.json"

tab_bench, tab_scen, tab_rag, tab_models, tab_live, tab_method = st.tabs(
    ["Benchmark results", "By scenario", "RAG retrieval", "Model comparison", "Live investigations", "Methodology"]
)

if not summary_path.exists():
    with tab_bench:
        st.warning("No benchmark results found. Run `python -m incidentlens.evaluation.runner` then `python -m incidentlens.evaluation.report`.")
    summary, runs = None, pd.DataFrame()
else:
    summary = json.loads(summary_path.read_text())
    runs = pd.read_csv(runs_path) if runs_path.exists() else pd.DataFrame()

COLORS = {"single_llm_telemetry": "#8b98a9", "single_llm_rag_mcp": "#4c9be8", "multi_agent": "#22c55e"}


def pct(v):
    return "n/a" if v is None or (isinstance(v, float) and v != v) else f"{100 * v:.0f}%"


if summary:
    by_cfg = pd.DataFrame(summary["by_config"])
    with tab_bench:
        badge("historical", f"  generated {summary['generated_at'][:16].replace('T', ' ')} UTC from {', '.join(summary['run_files'])}")
        st.caption("Real faults injected into the local platform, real traffic, investigations on a CPU-only 4 vCPU machine. Small samples: read the confidence intervals.")
        cols = st.columns(len(by_cfg))
        for col, (_, r) in zip(cols, by_cfg.iterrows()):
            col.markdown(f"**{CONFIG_LABELS.get(r['config'], r['config'])}**")
            col.metric("Root-cause accuracy", pct(r["root_cause_accuracy"]), help=f"95% CI {pct(r['accuracy_ci95_low'])} - {pct(r['accuracy_ci95_high'])}, n={r['investigations']}")
            col.metric("False-positive rate", pct(r["false_positive_rate"]))
            col.metric("Evidence grounded", pct(r["evidence_grounded_rate"]))
            col.metric("Mean / p95 latency", f"{r['latency_mean_s']:.0f} / {r['latency_p95_s']:.0f} s")
        metrics = [
            ("root_cause_accuracy", "Root-cause accuracy"),
            ("fault_detection_rate", "Fault detected"),
            ("evidence_grounded_rate", "Evidence grounded"),
            ("evidence_relevant_rate", "Evidence relevant"),
            ("rag_hit_rate", "Runbook retrieved"),
            ("tool_success_rate", "MCP tool success"),
        ]
        fig = go.Figure()
        for _, r in by_cfg.iterrows():
            fig.add_bar(name=CONFIG_LABELS.get(r["config"], r["config"]), x=[m[1] for m in metrics],
                        y=[(r.get(m[0]) if pd.notna(r.get(m[0])) else 0) * 100 for m in metrics], marker_color=COLORS.get(r["config"]))
        fig.update_layout(**PLOT_LAYOUT, barmode="group", height=380, yaxis_title="%", yaxis_range=[0, 105], title="Quality metrics by configuration")
        st.plotly_chart(fig, width="stretch")
        c1, c2 = st.columns(2)
        fig = go.Figure()
        for _, r in by_cfg.iterrows():
            fig.add_bar(name="mean", x=[CONFIG_LABELS.get(r["config"])], y=[r["latency_mean_s"]], marker_color=COLORS.get(r["config"]), showlegend=False)
            fig.add_scatter(x=[CONFIG_LABELS.get(r["config"])], y=[r["latency_p95_s"]], mode="markers", marker=dict(color="#f59e0b", size=14, symbol="diamond"), name="p95", showlegend=False)
        fig.update_layout(**PLOT_LAYOUT, height=320, title="Latency per investigation (s) - bar mean, diamond p95")
        c1.plotly_chart(fig, width="stretch")
        tok = by_cfg[["config", "prompt_tokens_mean", "completion_tokens_mean"]].melt("config", var_name="kind", value_name="tokens")
        tok["config"] = tok["config"].map(CONFIG_LABELS)
        fig = px.bar(tok, x="config", y="tokens", color="kind", title="Tokens per investigation (local inference cost: $0)")
        fig.update_layout(**PLOT_LAYOUT, height=320, xaxis_title=None)
        c2.plotly_chart(fig, width="stretch")
        st.dataframe(by_cfg, hide_index=True, width="stretch")
        report = res_dir / "EVALUATION_REPORT.md"
        if report.exists():
            st.download_button("Download full evaluation report (Markdown)", report.read_text(), file_name="EVALUATION_REPORT.md")

    with tab_scen:
        badge("historical")
        bs = pd.DataFrame(summary["by_scenario"])
        if not bs.empty:
            piv = bs.pivot(index="config", columns="scenario", values="root_cause_accuracy").reindex([c for c in CONFIG_LABELS if c in bs["config"].unique()])
            fig = px.imshow(piv * 100, text_auto=".0f", color_continuous_scale="RdYlGn", zmin=0, zmax=100, aspect="auto",
                            labels=dict(color="accuracy %"), title="Root-cause accuracy (%) by scenario")
            fig.update_yaxes(ticktext=[CONFIG_LABELS[c] for c in piv.index], tickvals=list(range(len(piv.index))))
            fig.update_layout(**{k: v for k, v in PLOT_LAYOUT.items() if k != "legend"}, height=320)
            st.plotly_chart(fig, width="stretch")
        bt = pd.DataFrame(summary.get("by_traffic", []))
        if not bt.empty:
            fig = px.bar(bt, x="traffic", y="root_cause_accuracy", color="config", barmode="group", title="Accuracy by traffic level",
                         category_orders={"traffic": ["low", "medium", "high"]}, color_discrete_map=COLORS)
            fig.update_layout(**PLOT_LAYOUT, height=300, yaxis_tickformat=".0%")
            st.plotly_chart(fig, width="stretch")
        if not runs.empty:
            st.markdown("**Every benchmark investigation**")
            cols = [c for c in ["scenario", "config", "traffic", "rep", "distractor_deploy", "predicted_category", "root_cause_correct", "confidence",
                                "evidence_grounded", "evidence_items", "tool_calls", "duration_s", "total_tokens", "status", "model"] if c in runs.columns]
            sc = st.multiselect("Scenario", sorted(runs["scenario"].unique()))
            v = runs[runs["scenario"].isin(sc)] if sc else runs
            st.dataframe(v[cols], hide_index=True, width="stretch", height=360)
            if (s.data_dir / "eval_raw").exists():
                st.caption("Full raw records (including every tool output the LLM saw) are in data/eval_raw/ on this machine.")

if rag_path.exists():
    rag = json.loads(rag_path.read_text())
    with tab_rag:
        badge("historical", "  standalone labeled-query benchmark of the runbook index")
        sm = rag["summary"]
        k = st.columns(5)
        k[0].metric("hit@1", pct(sm["hit_at_1"]))
        k[1].metric("hit@3", pct(sm["hit_at_3"]))
        k[2].metric("MRR", f"{sm['mrr']:.2f}")
        k[3].metric("Queries", sm["queries"])
        k[4].metric("Mean latency", f"{sm['latency_ms_mean']:.0f} ms")
        qdf = pd.DataFrame(rag["queries"])
        qdf["relevant"] = qdf["relevant"].map(", ".join)
        qdf["retrieved"] = qdf["retrieved"].map(", ".join)
        st.dataframe(qdf[["query", "relevant", "retrieved", "hit_at_1", "reciprocal_rank", "top_score", "latency_ms"]], hide_index=True, width="stretch", height=420)
else:
    with tab_rag:
        st.info("Run `python -m incidentlens.evaluation.rag_benchmark` to produce results/rag_benchmark.json.")

with tab_models:
    if summary and summary.get("model_comparison"):
        badge("historical", "  multi-agent configuration, same scenarios")
        mc = pd.DataFrame(summary["model_comparison"])
        st.dataframe(mc[["model", "investigations", "root_cause_accuracy", "false_positive_rate", "evidence_grounded_rate", "latency_mean_s", "latency_p95_s", "total_tokens_mean"]],
                     hide_index=True, width="stretch")
        fig = px.bar(mc, x="model", y=["root_cause_accuracy", "evidence_grounded_rate"], barmode="group", title="Quality by model")
        fig.update_layout(**PLOT_LAYOUT, height=320, yaxis_tickformat=".0%")
        st.plotly_chart(fig, width="stretch")
    else:
        st.info("No model comparison in the benchmark results yet.")
    st.caption("Claude (Anthropic API) is supported as an optional provider (set ANTHROPIC_API_KEY and IL_LLM_PROVIDER=anthropic) but was not benchmarked: no key was available.")

with tab_live:
    badge("live", "  computed now from investigations stored by this installation (no ground truth: outcomes come from operator review)")
    rows = IncidentStore().list(1000)
    if not rows:
        st.info("No live investigations yet.")
    else:
        df = pd.DataFrame(rows)
        agg = df.groupby("config").agg(investigations=("id", "count"), mean_duration_s=("duration_s", "mean"),
                                        p95_duration_s=("duration_s", lambda x: x.quantile(0.95)),
                                        mean_tokens_in=("tokens_in", "mean"), mean_tokens_out=("tokens_out", "mean"),
                                        degraded=("status", lambda x: int((x == "degraded").sum())), failed=("status", lambda x: int((x == "failed").sum())))
        st.dataframe(agg.reset_index(), hide_index=True, width="stretch")
        tool_rows = []
        for r in rows:
            tr = json.loads(r["trace_json"] or "{}")
            for c in tr.get("tool_calls", []) or []:
                tool_rows.append({"tool": c.get("tool"), "ok": c.get("ok"), "duration_ms": c.get("duration_ms")})
        if tool_rows:
            tdf = pd.DataFrame(tool_rows)
            ts = tdf.groupby("tool").agg(calls=("ok", "count"), success_rate=("ok", "mean"), p95_ms=("duration_ms", lambda x: x.quantile(0.95))).reset_index()
            st.markdown("**MCP tool reliability (live)**")
            st.dataframe(ts, hide_index=True, width="stretch")
        rev = df[df["outcome"] != "unreviewed"]
        if len(rev):
            st.markdown("**Operator-reviewed outcomes**")
            st.dataframe(rev.groupby(["config", "outcome"]).size().reset_index(name="count"), hide_index=True, width="stretch")

with tab_method:
    st.caption("Documentation (docs/evaluation_methodology.md): how the benchmark numbers are produced.")
    doc = Path(__file__).resolve().parents[3] / "docs" / "evaluation_methodology.md"
    st.markdown(doc.read_text() if doc.exists() else "See docs/evaluation_methodology.md")
