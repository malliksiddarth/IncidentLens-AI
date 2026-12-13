"""Aggregate benchmark records into CSV/JSON tables, Plotly charts and a Markdown report.

    python -m incidentlens.evaluation.report                     # all results/runs/*.jsonl
    python -m incidentlens.evaluation.report --runs results/runs/main-*.jsonl
"""

from __future__ import annotations

import argparse
import csv
import glob
import json
import math
import statistics
from datetime import UTC, datetime
from pathlib import Path

from incidentlens.agents.investigator import CONFIG_LABELS
from incidentlens.config import get_settings

CONFIG_ORDER = ["single_llm_telemetry", "single_llm_rag_mcp", "multi_agent"]


def load_records(paths: list[Path]) -> list[dict]:
    rows = []
    for p in paths:
        for line in Path(p).read_text().splitlines():
            if line.strip():
                rows.append(json.loads(line))
    return rows


def _mean(vals):
    vals = [float(v) for v in vals if v is not None]
    return statistics.mean(vals) if vals else None


def _p95(vals):
    vals = sorted(float(v) for v in vals if v is not None)
    if not vals:
        return None
    k = max(0, math.ceil(0.95 * len(vals)) - 1)
    return vals[k]


def _wilson(successes: int, n: int, z: float = 1.96) -> tuple[float | None, float | None]:
    if n == 0:
        return None, None
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def aggregate(scores: list[dict], keys: tuple[str, ...] = ("config",)) -> list[dict]:
    groups: dict[tuple, list[dict]] = {}
    for r in scores:
        groups.setdefault(tuple(r.get(k) for k in keys), []).append(r)
    out = []
    for gk, rs in groups.items():
        n = len(rs)
        faults = [r for r in rs if r["scenario"] != "healthy"]
        healthy = [r for r in rs if r["scenario"] == "healthy"]
        correct = sum(bool(r["root_cause_correct"]) for r in rs)
        lo, hi = _wilson(correct, n)
        ev_items = sum(r["evidence_items"] or 0 for r in rs)
        ev_grounded = sum(r["evidence_grounded"] or 0 for r in rs)
        rel_rows = [r for r in faults if r.get("evidence_relevant") is not None]
        rel_items = sum(r["evidence_items"] or 0 for r in rel_rows)
        tool_calls = sum(r["tool_calls"] or 0 for r in rs)
        tool_ok = sum(r["tool_calls_ok"] or 0 for r in rs)
        rag_rows = [r for r in rs if r.get("rag_hit") is not None]
        row = {k: v for k, v in zip(keys, gk)}
        row.update(
            {
                "investigations": n,
                "failed_runs": sum(r["status"] == "failed" for r in rs),
                "degraded_runs": sum(r["status"] == "degraded" for r in rs),
                "root_cause_accuracy": correct / n,
                "accuracy_ci95_low": lo,
                "accuracy_ci95_high": hi,
                "fault_detection_rate": (sum(bool(r["incident_detected"]) for r in faults) / len(faults)) if faults else None,
                "false_positive_rate": (sum(bool(r["false_positive"]) for r in healthy) / len(healthy)) if healthy else None,
                "healthy_runs": len(healthy),
                "evidence_items_total": ev_items,
                "evidence_grounded_rate": (ev_grounded / ev_items) if ev_items else None,
                "unsupported_claims_total": ev_items - ev_grounded,
                "unsupported_claims_per_run": (ev_items - ev_grounded) / n,
                "evidence_relevant_rate": (sum(r["evidence_relevant"] or 0 for r in rel_rows) / rel_items) if rel_items else None,
                "rag_hit_rate": (sum(bool(r["rag_hit"]) for r in rag_rows) / len(rag_rows)) if rag_rows else None,
                "rag_mrr": _mean(r["rag_rr"] for r in rag_rows),
                "tool_calls_total": tool_calls,
                "tool_success_rate": (tool_ok / tool_calls) if tool_calls else None,
                "llm_selected_tool_calls_per_run": _mean(r["llm_selected_tool_calls"] for r in rs),
                "latency_mean_s": _mean(r["duration_s"] for r in rs),
                "latency_p95_s": _p95(r["duration_s"] for r in rs),
                "llm_calls_per_run": _mean(r["llm_calls"] for r in rs),
                "failed_llm_calls_total": sum(r.get("failed_llm_calls") or 0 for r in rs),
                "prompt_tokens_mean": _mean(r["prompt_tokens"] for r in rs),
                "completion_tokens_mean": _mean(r["completion_tokens"] for r in rs),
                "total_tokens_mean": _mean(r["total_tokens"] for r in rs),
                "cost_usd_total": sum(r.get("cost_usd") or 0 for r in rs),
                "mean_confidence": _mean(r["confidence"] for r in rs),
                "mean_confidence_when_wrong": _mean(r["confidence"] for r in rs if not r["root_cause_correct"]),
            }
        )
        out.append(row)
    order = {c: i for i, c in enumerate(CONFIG_ORDER)}
    out.sort(key=lambda r: tuple(order.get(r.get(k), 99) if k == "config" else str(r.get(k)) for k in keys))
    return out


def write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    cols = list(dict.fromkeys(k for r in rows for k in r))
    with path.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in r.items()})


def _fmt(v, pct=False, digits=2):
    if v is None:
        return "n/a"
    if isinstance(v, bool):
        return "yes" if v else "no"
    if pct:
        return f"{100 * v:.0f}%"
    if isinstance(v, float):
        return f"{v:.{digits}f}"
    return str(v)


def charts(main_summary: list[dict], by_scenario: list[dict], model_summary: list[dict], out_dir: Path) -> list[str]:
    import os

    import plotly
    import plotly.graph_objects as go
    import plotly.io as pio
    from plotly.subplots import make_subplots

    # render fully offline: bundled plotly.js, no MathJax CDN; reuse a local Chromium when one is available
    pio.defaults.plotlyjs = os.path.join(os.path.dirname(plotly.__file__), "package_data", "plotly.min.js")
    pio.defaults.mathjax = None
    if not os.environ.get("BROWSER_PATH") and os.path.exists("/opt/pw-browsers/chromium"):
        os.environ["BROWSER_PATH"] = "/opt/pw-browsers/chromium"
    out_dir.mkdir(parents=True, exist_ok=True)
    made = []
    colors = {"single_llm_telemetry": "#8b98a9", "single_llm_rag_mcp": "#4c9be8", "multi_agent": "#22c55e"}
    layout = dict(template="plotly_dark", paper_bgcolor="#0e1117", plot_bgcolor="#0e1117", font=dict(size=13))

    if main_summary:
        labels = [CONFIG_LABELS.get(r["config"], r["config"]) for r in main_summary]
        metrics = [
            ("root_cause_accuracy", "Root-cause accuracy"),
            ("evidence_grounded_rate", "Evidence grounded"),
            ("evidence_relevant_rate", "Evidence relevant (faults)"),
            ("tool_success_rate", "MCP tool success"),
        ]
        fig = go.Figure()
        for r, lab in zip(main_summary, labels):
            fig.add_bar(
                name=lab,
                x=[m[1] for m in metrics],
                y=[(r.get(m[0]) or 0) * 100 for m in metrics],
                marker_color=colors.get(r["config"]),
                text=[_fmt(r.get(m[0]), pct=True) for m in metrics],
                textposition="outside",
            )
        fig.update_layout(title="Quality by configuration (measured, local qwen2.5-3b)", yaxis_title="%", yaxis_range=[0, 110], barmode="group", **layout)
        p = out_dir / "quality_by_config.png"
        fig.write_image(p, width=1100, height=520, scale=2)
        made.append(p.name)

        fig = make_subplots(rows=1, cols=2, subplot_titles=("Investigation latency (s)", "Tokens per investigation"))
        for r, lab in zip(main_summary, labels):
            c = colors.get(r["config"])
            fig.add_bar(name=f"{lab} mean", x=[lab], y=[r["latency_mean_s"]], marker_color=c, showlegend=False, row=1, col=1,
                        text=[_fmt(r["latency_mean_s"], digits=0)], textposition="outside")
            fig.add_scatter(x=[lab], y=[r["latency_p95_s"]], mode="markers", marker=dict(symbol="line-ew-open", size=40, color="#f59e0b", line=dict(width=3)),
                            name="p95", showlegend=r is main_summary[0], row=1, col=1)
            fig.add_bar(name=lab, x=[lab], y=[r["total_tokens_mean"]], marker_color=c, showlegend=False, row=1, col=2,
                        text=[_fmt(r["total_tokens_mean"], digits=0)], textposition="outside")
        fig.update_layout(title="Cost of an investigation (CPU-only, 4 vCPU; local inference = $0)", **layout)
        p = out_dir / "latency_tokens_by_config.png"
        fig.write_image(p, width=1100, height=480, scale=2)
        made.append(p.name)

    if by_scenario:
        scen = sorted({r["scenario"] for r in by_scenario})
        cfgs = [c for c in CONFIG_ORDER if any(r["config"] == c for r in by_scenario)]
        z = [[next((r["root_cause_accuracy"] * 100 for r in by_scenario if r["config"] == c and r["scenario"] == s), None) for s in scen] for c in cfgs]
        txt = [[next((f"{r['root_cause_accuracy'] * 100:.0f}% (n={r['investigations']})" for r in by_scenario if r["config"] == c and r["scenario"] == s), "") for s in scen] for c in cfgs]
        fig = go.Figure(go.Heatmap(z=z, x=scen, y=[CONFIG_LABELS[c] for c in cfgs], text=txt, texttemplate="%{text}", colorscale="RdYlGn", zmin=0, zmax=100))
        fig.update_layout(title="Root-cause accuracy by scenario (measured)", **layout)
        p = out_dir / "accuracy_by_scenario.png"
        fig.write_image(p, width=1100, height=420, scale=2)
        made.append(p.name)

    if model_summary and len(model_summary) > 1:
        labs = [f"{r['model']}<br>n={r.get('investigations', '?')}" for r in model_summary]
        fig = make_subplots(rows=1, cols=3, subplot_titles=("Root-cause accuracy %", "Evidence grounded %", "Mean latency (s)"))
        for i, key in enumerate(["root_cause_accuracy", "evidence_grounded_rate", "latency_mean_s"], 1):
            vals = [(r.get(key) or 0) * (100 if key != "latency_mean_s" else 1) for r in model_summary]
            fig.add_bar(x=labs, y=vals, marker_color=["#22c55e", "#a855f7", "#f59e0b"][: len(labs)], showlegend=False, row=1, col=i,
                        text=[f"{v:.0f}" for v in vals], textposition="outside")
        fig.update_layout(title="Model comparison - multi-agent configuration (measured)", **layout)
        fig.update_yaxes(rangemode="tozero")
        for i, key in enumerate(["root_cause_accuracy", "evidence_grounded_rate", "latency_mean_s"], 1):
            top = max((r.get(key) or 0) * (100 if key != "latency_mean_s" else 1) for r in model_summary)
            fig.update_yaxes(range=[0, top * 1.18 or 1], row=1, col=i)
        p = out_dir / "model_comparison.png"
        fig.write_image(p, width=1100, height=440, scale=2)
        made.append(p.name)
    return made


def markdown_report(main_summary, by_scenario, by_traffic, model_summary, rag, scores, run_files, chart_files) -> str:
    now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    main_models = sorted({r["model"] for r in scores})
    models = sorted(set(main_models) | {r["model"] for r in model_summary or []})
    extra = sum(r["investigations"] for r in model_summary or [] if r["model"] not in main_models)
    lines = [
        "# IncidentLens AI - Benchmark Report",
        "",
        f"_Generated {now} from {', '.join(Path(f).name for f in run_files)}. Main tables: {len(scores)} investigations with "
        f"{', '.join(main_models)}" + (f"; the model comparison adds {extra} with other models" if extra else "") + "._",
        "",
        "**Status of these numbers:** measured on a single 4 vCPU / 15 GB RAM machine without a GPU, against real faults "
        "injected into the local prototype. Sample sizes are small; 95% Wilson intervals are shown for accuracy. "
        "Nothing here is extrapolated or estimated.",
        "",
        f"Models: {', '.join(models)} (local via Ollama, Q4_K_M GGUF). API cost of local inference: $0.",
        "",
    ]
    if main_summary:
        lines += ["## Configuration comparison", "", "| Metric | " + " | ".join(CONFIG_LABELS.get(r["config"], r["config"]) for r in main_summary) + " |",
                  "|---|" + "---|" * len(main_summary)]
        spec = [
            ("investigations", "Investigations", False),
            ("root_cause_accuracy", "Root-cause accuracy", True),
            ("accuracy_ci95_low", "  95% CI low", True),
            ("accuracy_ci95_high", "  95% CI high", True),
            ("fault_detection_rate", "Fault detected (fault scenarios)", True),
            ("false_positive_rate", "False-positive rate (healthy scenario)", True),
            ("evidence_grounded_rate", "Evidence grounded in tool output", True),
            ("unsupported_claims_per_run", "Unsupported evidence claims / run", False),
            ("evidence_relevant_rate", "Evidence relevant to injected fault", True),
            ("rag_hit_rate", "Expected runbook retrieved", True),
            ("rag_mrr", "Runbook MRR", False),
            ("tool_success_rate", "MCP tool-call success", True),
            ("llm_selected_tool_calls_per_run", "LLM-chosen tool calls / run", False),
            ("latency_mean_s", "Latency mean (s)", False),
            ("latency_p95_s", "Latency p95 (s)", False),
            ("llm_calls_per_run", "LLM calls / run", False),
            ("total_tokens_mean", "Tokens / run (prompt+completion)", False),
            ("failed_runs", "Failed runs", False),
            ("degraded_runs", "Degraded runs (an agent fell back)", False),
            ("mean_confidence_when_wrong", "Mean self-reported confidence when wrong", False),
        ]
        for key, label, pct in spec:
            lines.append(f"| {label} | " + " | ".join(_fmt(r.get(key), pct=pct) for r in main_summary) + " |")
        lines.append("")
    for name in chart_files:
        lines += [f"![{name}](charts/{name})", ""]
    if by_scenario:
        lines += ["## Accuracy by scenario", "", "| Scenario | Config | n | Accuracy | Grounded evidence | Mean latency (s) | Typical wrong answers |", "|---|---|---|---|---|---|---|"]
        for r in by_scenario:
            wrong = [s["predicted_category"] for s in scores if s["scenario"] == r["scenario"] and s["config"] == r["config"] and not s["root_cause_correct"]]
            wrong_txt = ", ".join(f"{w} x{wrong.count(w)}" for w in dict.fromkeys(wrong)) or "-"
            lines.append(
                f"| {r['scenario']} | {CONFIG_LABELS.get(r['config'], r['config'])} | {r['investigations']} | {_fmt(r['root_cause_accuracy'], True)} | "
                f"{_fmt(r['evidence_grounded_rate'], True)} | {_fmt(r['latency_mean_s'], digits=0)} | {wrong_txt} |"
            )
        lines.append("")
    if by_traffic:
        lines += ["## Accuracy by traffic level", "", "| Traffic | Config | n | Accuracy |", "|---|---|---|---|"]
        for r in by_traffic:
            lines.append(f"| {r['traffic']} | {CONFIG_LABELS.get(r['config'], r['config'])} | {r['investigations']} | {_fmt(r['root_cause_accuracy'], True)} |")
        lines.append("")
    if model_summary:
        lines += ["## Model comparison (multi-agent configuration)", "", "| Model | n | Accuracy | Grounded evidence | FP rate | Mean latency (s) | Tokens / run |", "|---|---|---|---|---|---|---|"]
        for r in model_summary:
            lines.append(
                f"| {r['model']} | {r['investigations']} | {_fmt(r['root_cause_accuracy'], True)} | {_fmt(r['evidence_grounded_rate'], True)} | "
                f"{_fmt(r['false_positive_rate'], True)} | {_fmt(r['latency_mean_s'], digits=0)} | {_fmt(r['total_tokens_mean'], digits=0)} |"
            )
        lines += ["", "Claude (Anthropic API) is implemented as an optional provider but was **not benchmarked**: no API key was available in the build environment.", ""]
    if rag:
        s = rag["summary"]
        lines += [
            "## Standalone RAG retrieval benchmark",
            "",
            f"{s['queries']} hand-labeled symptom queries against the runbook index ({s['embedding_model']}, top-{s['top_k']}).",
            "",
            "| hit@1 | hit@3 | hit@k | primary doc @1 | MRR | mean latency (ms) |",
            "|---|---|---|---|---|---|",
            f"| {_fmt(s['hit_at_1'], True)} | {_fmt(s['hit_at_3'], True)} | {_fmt(s.get('hit_at_' + str(s['top_k'])), True)} | {_fmt(s['primary_doc_at_1'], True)} | "
            f"{_fmt(s['mrr'])} | {_fmt(s['latency_ms_mean'], digits=0)} |",
            "",
            "Misses / partial hits:",
            "",
        ]
        for q in rag["queries"]:
            if not q["hit_at_1"]:
                lines.append(f"- `{q['query']}` -> retrieved {q['retrieved']}, expected {q['relevant']}")
        lines.append("")
    lines += [
        "## Metric definitions",
        "",
        "- **Root-cause accuracy**: predicted `root_cause_category` equals the category of the injected fault (`no_incident` for the healthy scenario).",
        "- **False-positive rate**: healthy-scenario investigations that reported an incident.",
        "- **Evidence grounded**: an evidence item's `quote` is found (normalised substring, or >=80% token overlap with every number present) in the tool outputs that configuration actually received. Ungrounded items are counted as unsupported claims.",
        "- **Evidence relevant**: grounded evidence that mentions a signal of the injected fault (transparent regex list in `incidentlens/evaluation/scoring.py`).",
        "- **Runbook retrieved / MRR**: the expected runbook for the scenario among the documents the configuration retrieved (configuration 1 has no retrieval).",
        "- **MCP tool success**: tool calls that returned a result (`isError` false) / all tool calls. Configuration 1 reads telemetry directly and makes no MCP calls.",
        "- **Latency**: wall-clock time of the whole investigation, including MCP calls and every LLM call.",
        "",
    ]
    return "\n".join(lines)

README_START, README_END = "<!-- results:start -->", "<!-- results:end -->"


def readme_section(summary: dict, scores: list[dict]) -> str:
    """Compact results tables for README.md, generated from the same aggregates as EVALUATION_REPORT.md."""
    by_cfg = summary["by_config"]
    if not by_cfg:
        return "_No benchmark results yet: run `make bench` and `make report`._"
    heads = [CONFIG_LABELS.get(r["config"], r["config"]) for r in by_cfg]
    models = sorted({r["model"] for r in scores})
    extra = sum(r["investigations"] for r in summary.get("model_comparison") or [] if r["model"] not in models)
    lines = [
        f"_Generated by `python -m incidentlens.evaluation.report --update-readme` from {', '.join(summary['run_files'])}. "
        f"Main tables: {sum(r['investigations'] for r in by_cfg)} investigations with {', '.join(models)} on CPU"
        + (f"; the model comparison adds {extra} with other models" if extra else "")
        + ". Historical benchmark results, not a live measurement._",
        "",
        "| Metric | " + " | ".join(heads) + " |",
        "|---|" + "---|" * len(by_cfg),
    ]

    def row(label, fn):
        lines.append(f"| {label} | " + " | ".join(fn(r) for r in by_cfg) + " |")

    row("Investigations", lambda r: str(r["investigations"]))
    row("Root-cause accuracy (95% CI)", lambda r: f"{_fmt(r['root_cause_accuracy'], True)} ({_fmt(r['accuracy_ci95_low'], True)}–{_fmt(r['accuracy_ci95_high'], True)})")
    row("Fault detected (fault scenarios)", lambda r: _fmt(r["fault_detection_rate"], True))
    row("False positives (healthy scenario)", lambda r: f"{_fmt(r['false_positive_rate'], True)} of {r['healthy_runs']}")
    row("Evidence quotes found in tool output", lambda r: _fmt(r["evidence_grounded_rate"], True))
    row("Unsupported evidence claims / run", lambda r: _fmt(r["unsupported_claims_per_run"]))
    row("Evidence relevant to the injected fault", lambda r: _fmt(r["evidence_relevant_rate"], True))
    row("Expected runbook retrieved", lambda r: _fmt(r["rag_hit_rate"], True))
    row("MCP tool-call success", lambda r: _fmt(r["tool_success_rate"], True))
    row("Latency mean / p95 (s)", lambda r: f"{_fmt(r['latency_mean_s'], digits=0)} / {_fmt(r['latency_p95_s'], digits=0)}")
    row("LLM calls / run", lambda r: _fmt(r["llm_calls_per_run"], digits=1))
    row("Tokens / run", lambda r: _fmt(r["total_tokens_mean"], digits=0))
    row("Degraded / failed runs", lambda r: f"{r['degraded_runs']} / {r['failed_runs']}")
    row("API cost", lambda r: f"${r['cost_usd_total']:.2f}")
    scen = summary["by_scenario"]
    if scen:
        names = list(dict.fromkeys(r["scenario"] for r in scen))
        lines += ["", "Root-cause accuracy by scenario (correct / investigations):", "", "| Scenario | " + " | ".join(heads) + " |", "|---|" + "---|" * len(by_cfg)]
        for name in names:
            cells = []
            for c in by_cfg:
                m = next((r for r in scen if r["scenario"] == name and r["config"] == c["config"]), None)
                cells.append(f"{round(m['root_cause_accuracy'] * m['investigations'])} / {m['investigations']}" if m else "n/a")
            lines.append(f"| {name} | " + " | ".join(cells) + " |")
    if summary.get("model_comparison"):
        lines += ["", "Model comparison, multi-agent configuration, same scenarios:", "", "| Model | n | Accuracy | Evidence grounded | Latency mean (s) | Tokens / run |", "|---|---|---|---|---|---|"]
        for r in summary["model_comparison"]:
            lines.append(f"| {r['model']} | {r['investigations']} | {_fmt(r['root_cause_accuracy'], True)} | {_fmt(r['evidence_grounded_rate'], True)} | "
                         f"{_fmt(r['latency_mean_s'], digits=0)} | {_fmt(r['total_tokens_mean'], digits=0)} |")
    if summary.get("rag"):
        g = summary["rag"]
        lines += ["", f"Standalone retrieval benchmark ({g['queries']} labelled queries, {g['embedding_model'].split('/')[-1]}): "
                  f"hit@1 {_fmt(g['hit_at_1'], True)}, hit@3 {_fmt(g['hit_at_3'], True)}, MRR {_fmt(g['mrr'])}, "
                  f"{_fmt(g['latency_ms_mean'], digits=0)} ms per query."]
    return "\n".join(lines)


def update_readme(readme: Path, section: str) -> bool:
    text = readme.read_text()
    if README_START not in text or README_END not in text:
        return False
    head, rest = text.split(README_START, 1)
    _, tail = rest.split(README_END, 1)
    readme.write_text(f"{head}{README_START}\n{section}\n{README_END}{tail}")
    return True


def build(run_files: list[Path], out_dir: Path, main_tag: str = "main", make_charts: bool = True) -> dict:
    recs = load_records(run_files)
    scores = [r["score"] for r in recs]
    main = [s for s in scores if s["tag"] == main_tag]
    default_model = main[0]["model"] if main else None
    main_summary = aggregate(main)
    by_scenario = aggregate(main, ("config", "scenario"))
    by_traffic = aggregate(main, ("config", "traffic"))
    ma = [s for s in scores if s["config"] == "multi_agent"]
    if default_model:
        # compare models on the same scenario mix: only scenarios that the alternative model also ran
        alt_scen = {s["scenario"] for s in ma if s["model"] != default_model}
        ma = [s for s in ma if s["model"] != default_model or s["scenario"] in alt_scen]
    model_summary = aggregate(ma, ("model",)) if len({s["model"] for s in ma}) > 1 else []
    out_dir.mkdir(parents=True, exist_ok=True)
    write_csv(out_dir / "benchmark_runs.csv", scores)
    write_csv(out_dir / "benchmark_summary.csv", main_summary)
    write_csv(out_dir / "benchmark_by_scenario.csv", by_scenario)
    write_csv(out_dir / "model_comparison.csv", model_summary)
    rag_path = out_dir / "rag_benchmark.json"
    rag = json.loads(rag_path.read_text()) if rag_path.exists() else None
    summary = {
        "generated_at": datetime.now(UTC).isoformat(),
        "run_files": [Path(f).name for f in run_files],
        "by_config": main_summary,
        "by_scenario": by_scenario,
        "by_traffic": by_traffic,
        "model_comparison": model_summary,
        "rag": rag["summary"] if rag else None,
    }
    (out_dir / "benchmark_summary.json").write_text(json.dumps(summary, indent=2))
    chart_files = []
    if make_charts:
        try:
            chart_files = charts(main_summary, by_scenario, model_summary, out_dir / "charts")
        except Exception as exc:  # chart export needs kaleido + Chrome/Chromium; the tables are still written
            print(f"chart export failed: {exc}")
    (out_dir / "EVALUATION_REPORT.md").write_text(
        markdown_report(main_summary, by_scenario, by_traffic, model_summary, rag, main, run_files, chart_files)
    )
    return summary


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", nargs="*", default=None)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--main-tag", default="main")
    ap.add_argument("--update-readme", action="store_true", help="rewrite the results tables between the markers in README.md")
    a = ap.parse_args()
    s = get_settings()
    out = a.out or s.results_dir
    files = [Path(p) for pat in (a.runs or [str(out / "runs" / "*.jsonl")]) for p in sorted(glob.glob(pat))]
    if not files:
        raise SystemExit("no benchmark run files found")
    summary = build(files, out, a.main_tag)
    print(json.dumps(summary["by_config"], indent=1))
    if a.update_readme:
        main_scores = [r["score"] for r in load_records(files) if r["score"]["tag"] == a.main_tag]
        readme = Path(__file__).resolve().parents[2] / "README.md"
        print("README updated" if update_readme(readme, readme_section(summary, main_scores)) else "README markers not found")


if __name__ == "__main__":
    main()
