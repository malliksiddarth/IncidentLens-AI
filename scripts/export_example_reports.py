"""Export real investigation reports from a benchmark run into docs/example_reports/ (Markdown + JSON).

    python scripts/export_example_reports.py                 # latest run in data/eval_raw, multi-agent config
    python scripts/export_example_reports.py --run main-2026... --config single_llm_rag_mcp

Each file is a verbatim investigation produced by the system; the injected scenario and the score are appended
*after* the report, for the reader's benefit (the agents never saw them).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def render(rec: dict) -> str:
    res, score, ep = rec["result"], rec["score"], rec["episode"]
    rep = res.get("report") or {}
    u = res.get("usage", {})
    lines = [
        f"# Investigation {res.get('investigation_id')} ({res.get('config_label')})",
        "",
        f"*Window* {res.get('window_start')} → {res.get('window_end')} · *model* {res.get('provider')}/{res.get('model')} · "
        f"*status* {res.get('status')} · *duration* {res.get('duration_s')} s · *LLM calls* {u.get('llm_calls')} · "
        f"*tokens* {u.get('total_tokens')} · *MCP calls* {len(res.get('tool_calls', []))}",
        "",
        f"## {rep.get('severity')} - `{rep.get('root_cause_category')}` (confidence {rep.get('confidence')})",
        "",
        rep.get("root_cause_summary", ""),
        "",
        "### Evidence",
        "",
    ]
    for e, chk in zip(rep.get("evidence", []), score.get("evidence_check", []) or [{}] * 10):
        mark = "grounded" if chk.get("grounded") else "NOT found in tool output"
        quote = " ".join(str(e.get("quote", "")).split())  # one line, so the blockquote renders
        lines.append(f"- **{e.get('source')}**: {e.get('finding')}  \n  > {quote}  \n  _(scorer: {mark})_")
    lines += ["", "### Alternative hypotheses", ""]
    lines += [f"- `{h.get('category')}`: {h.get('explanation')} (less likely: {h.get('why_less_likely')})" for h in rep.get("alternative_hypotheses", [])] or ["- none given"]
    lines += ["", "### Remediation", ""]
    lines += [f"{i}. **{r.get('action')}** - {r.get('rationale')} (risk {r.get('risk')}, approval {'required' if r.get('requires_approval') else 'not required'}, {r.get('runbook_citation')})"
              for i, r in enumerate(rep.get("remediation_steps", []), 1)] or ["none given"]
    lines += ["", "### Uncertainty", "", rep.get("uncertainty", ""), "", "### Timeline", ""]
    lines += [f"- `{t.get('time')}` {t.get('event')}" for t in rep.get("timeline", [])] or ["- none given"]
    lines += ["", "### MCP tool calls", "", "| agent | tool | ok | chosen by LLM | ms | arguments |", "|---|---|---|---|---|---|"]
    for c in res.get("tool_calls", []):
        lines.append(f"| {c.get('agent')} | {c.get('tool')} | {c.get('ok')} | {c.get('llm_selected')} | {c.get('duration_ms')} | `{json.dumps(c.get('arguments'))}` |")
    lines += ["", "### Runbook evidence (RAG)", ""]
    lines += [f"- {d.get('citation')} (score {d.get('score')})" for d in res.get("rag_documents", [])] or ["- none (no retrieval in this configuration)"]
    if res.get("agent_findings"):
        lines += ["", "### Specialist findings", ""]
        for k, f in res["agent_findings"].items():
            if isinstance(f, dict) and f.get("summary"):
                lines.append(f"- **{k}**: {f['summary']}")
    if res.get("errors"):
        lines += ["", "### Errors / degradations", ""] + [f"- {e}" for e in res["errors"]]
    lines += [
        "",
        "---",
        f"**For the reader (not visible to the agents):** injected scenario `{ep['scenario']}`, traffic `{ep['traffic']}`, "
        f"red-herring deployment `{ep['distractor_deploy']}`. Expected category `{score['expected_category']}`; "
        f"verdict **{'correct' if score['root_cause_correct'] else 'incorrect'}**; evidence grounded "
        f"{score['evidence_grounded']}/{score['evidence_items']}.",
    ]
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", default=None)
    ap.add_argument("--config", default="multi_agent")
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "example_reports")
    a = ap.parse_args()
    raw_root = ROOT / "data" / "eval_raw"
    runs = sorted((p for p in raw_root.iterdir() if p.is_dir()), key=lambda p: p.stat().st_mtime)
    run = raw_root / a.run if a.run else runs[-1]
    a.out.mkdir(parents=True, exist_ok=True)
    done = set()
    index = [
        "# Example investigation reports",
        "",
        f"Verbatim outputs of the `{a.config}` configuration from benchmark run `{run.name}` (first repetition of each",
        "scenario). They were **not** selected for quality: correct and incorrect reports are both here. They illustrate",
        "what the system produces; the aggregate numbers are in [results/EVALUATION_REPORT.md](../../results/EVALUATION_REPORT.md).",
        "",
        "| Scenario | Predicted category | Verdict | Evidence grounded | Duration (s) | Report |",
        "|---|---|---|---|---|---|",
    ]
    for f in sorted(run.glob(f"*_{a.config}.json")):
        rec = json.loads(f.read_text())
        sc = rec["episode"]["scenario"]
        if sc in done:
            continue
        done.add(sc)
        (a.out / f"{sc}_{a.config}.md").write_text(render(rec))
        light = {k: v for k, v in rec["result"].items() if k != "observations"}
        (a.out / f"{sc}_{a.config}.json").write_text(json.dumps(light, indent=2, default=str))
        score = rec["score"]
        index.append(
            f"| {sc} | `{score['predicted_category']}` | {'correct' if score['root_cause_correct'] else 'incorrect'} | "
            f"{score['evidence_grounded']}/{score['evidence_items']} | {rec['result'].get('duration_s')} | "
            f"[{sc}_{a.config}.md]({sc}_{a.config}.md) |"
        )
        print("wrote", sc)
    (a.out / "README.md").write_text("\n".join(index) + "\n")


if __name__ == "__main__":
    main()
