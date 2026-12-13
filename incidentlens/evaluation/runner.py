"""Benchmark harness: inject real faults, generate real traffic, investigate, score.

One *episode* = reset -> settle traffic -> baseline traffic -> (optional benign deploy) -> inject fault
-> traffic under fault -> stop traffic -> run every configuration on the *same* time window
(fault still active, so "live" tools such as get_database_status see the same state) -> reset.

The ground-truth label of the episode is only read here, after the investigations finish, to
score them. Investigations never receive it: they get a generic trigger and a time window.

    python -m incidentlens.evaluation.runner --reps 3                       # full benchmark
    python -m incidentlens.evaluation.runner --scenarios healthy db_outage --reps 1 --configs multi_agent
    python -m incidentlens.evaluation.runner --model qwen2.5-1.5b-instruct --tag model-1.5b --configs multi_agent
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import time
import traceback
from datetime import UTC, datetime
from pathlib import Path

from incidentlens.agents.investigator import CONFIG_LABELS, CONFIGS, DEFAULT_TRIGGER, investigate
from incidentlens.agents.llm import make_llm
from incidentlens.config import get_settings
from incidentlens.environment.faults import SCENARIOS, FaultInjector
from incidentlens.environment.traffic import PROFILES, TrafficGenerator
from incidentlens.evaluation.scoring import score_investigation
from incidentlens.telemetry.readers import to_iso

log = logging.getLogger("incidentlens.eval")
TRAFFIC_LEVELS = ["low", "medium", "high"]
LIGHT_KEYS = ("observations",)  # dropped from the committed per-investigation records (kept in data/eval_raw)


def plan_episodes(scenarios: list[str], reps: int, distractor_every: int = 2, start_rep: int = 0) -> list[dict]:
    """Deterministic plan: traffic level rotates per rep (offset per scenario); every Nth rep adds a
    benign configuration deployment shortly before the fault (a realistic red herring)."""
    eps = []
    for rep in range(start_rep, start_rep + reps):
        for si, sc in enumerate(scenarios):
            eps.append(
                {
                    "scenario": sc,
                    "rep": rep,
                    "traffic": TRAFFIC_LEVELS[(rep + si) % len(TRAFFIC_LEVELS)],
                    "distractor_deploy": distractor_every > 0 and rep % distractor_every == 1,
                    "seed": 1000 + rep * 37 + si,
                }
            )
    return eps


def _mlflow(tracking_dir: Path):
    # local tracking only: no usage telemetry to MLflow's servers, no assistant hints in the logs
    os.environ.setdefault("MLFLOW_DISABLE_TELEMETRY", "true")
    os.environ.setdefault("DO_NOT_TRACK", "true")
    os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
    try:
        import mlflow

        tracking_dir.mkdir(parents=True, exist_ok=True)
        mlflow.set_tracking_uri(f"sqlite:///{tracking_dir / 'mlflow.db'}")
        if mlflow.get_experiment_by_name("incidentlens-benchmark") is None:
            mlflow.create_experiment("incidentlens-benchmark", artifact_location=(tracking_dir / "artifacts").as_uri())
        mlflow.set_experiment("incidentlens-benchmark")
        return mlflow
    except Exception as exc:  # MLflow is optional for the harness itself
        log.warning("MLflow unavailable, continuing without it: %s", exc)
        return None


class BenchmarkRunner:
    def __init__(
        self,
        configs: list[str],
        provider: str | None,
        model: str | None,
        out_dir: Path,
        settle_s: float = 45,
        baseline_s: float = 50,
        fault_s: float = 70,
        tag: str = "main",
        use_mlflow: bool = True,
    ) -> None:
        self.s = get_settings()
        self.configs = configs
        self.provider = provider or self.s.llm_provider
        self.model = model
        self.out_dir = out_dir
        self.settle_s, self.baseline_s, self.fault_s = settle_s, baseline_s, fault_s
        self.tag = tag
        self.fi = FaultInjector()
        self.run_id = f"{tag}-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"
        self.raw_dir = self.s.data_dir / "eval_raw" / self.run_id
        self.records_path = out_dir / "runs" / f"{self.run_id}.jsonl"
        # isolated, empty incident-history DB: investigations in a benchmark never see each other's reports
        self.incident_db = self.raw_dir / "incident_history.db"
        self.mlflow = _mlflow(self.s.data_dir / "mlflow") if use_mlflow else None

    # ------------------------------------------------------------ episode ----
    def _traffic(self, level: str, seconds: float, seed: int) -> dict:
        return TrafficGenerator(rps=PROFILES[level], seed=seed).run(seconds)

    def stage_episode(self, ep: dict) -> dict:
        self.fi.reset_environment()
        self._traffic(ep["traffic"], self.settle_s, ep["seed"])  # flush 1m rate windows from the previous episode
        start = datetime.now(UTC)
        base_stats = self._traffic(ep["traffic"], self.baseline_s, ep["seed"] + 1)
        inj = self.fi.inject(ep["scenario"], seed=ep["seed"], distractor_deploy=ep["distractor_deploy"])
        fault_stats = self._traffic(ep["traffic"], self.fault_s, ep["seed"] + 2)
        end = datetime.now(UTC)
        return {
            "window_start": to_iso(start),
            "window_end": to_iso(end),
            "injection": inj,
            "traffic_baseline": base_stats,
            "traffic_fault": fault_stats,
        }

    async def investigate_episode(self, ep: dict, staged: dict, llm) -> list[dict]:
        rows = []
        for cfg in self.configs:
            t0 = time.time()
            try:
                res = await investigate(
                    cfg,
                    staged["window_start"],
                    staged["window_end"],
                    trigger=DEFAULT_TRIGGER,
                    llm=llm,
                    incident_db=self.incident_db,
                    save=False,
                    source="benchmark",
                )
            except Exception as exc:  # recorded as a failed investigation, never silently dropped
                res = {
                    "config": cfg,
                    "status": "failed",
                    "duration_s": round(time.time() - t0, 1),
                    "report": None,
                    "errors": [f"{type(exc).__name__}: {exc}", traceback.format_exc()[-2000:]],
                    "tool_calls": [],
                    "rag_documents": [],
                    "observations": [],
                    "usage": {},
                }
            score = score_investigation(res, ep["scenario"])
            record = {
                "benchmark_run": self.run_id,
                "tag": self.tag,
                "provider": self.provider,
                "model": llm.model,
                "config": cfg,
                "config_label": CONFIG_LABELS[cfg],
                "traffic": ep["traffic"],
                "rps": PROFILES[ep["traffic"]],
                "rep": ep["rep"],
                "distractor_deploy": ep["distractor_deploy"],
                "fault_seed": ep["seed"],
                "window_start": staged["window_start"],
                "window_end": staged["window_end"],
                "fault_traffic": staged["traffic_fault"],
                **score,
            }
            self.raw_dir.mkdir(parents=True, exist_ok=True)
            raw_path = self.raw_dir / f"{ep['scenario']}_r{ep['rep']}_{cfg}.json"
            raw_path.write_text(json.dumps({"episode": ep, "staged": staged, "score": record, "result": res}, default=str))
            light = {k: v for k, v in res.items() if k not in LIGHT_KEYS}
            with self.records_path.open("a") as fh:
                fh.write(json.dumps({"score": record, "result": light}, default=str) + "\n")
            if self.mlflow:
                try:
                    with self.mlflow.start_run(run_name=f"{ep['scenario']}-r{ep['rep']}-{cfg}", nested=True):
                        self.mlflow.log_params({k: record[k] for k in ("config", "model", "traffic", "rep", "scenario", "distractor_deploy")})
                        self.mlflow.log_metrics(
                            {
                                k: float(v)
                                for k, v in record.items()
                                if isinstance(v, (int, float, bool)) and v is not None and k not in ("rep", "fault_seed", "rps")
                            }
                        )
                        self.mlflow.log_dict(light.get("report") or {}, "report.json")
                except Exception as exc:
                    log.warning("mlflow logging failed: %s", exc)
            print(
                f"  {cfg:<22} {record['status']:<9} pred={record['predicted_category']:<38} "
                f"correct={record['root_cause_correct']!s:<5} grounded={record['evidence_grounded']}/{record['evidence_items']} "
                f"{record['duration_s']}s tokens={record['total_tokens']}",
                flush=True,
            )
            rows.append(record)
        return rows

    def run(self, episodes: list[dict]) -> list[dict]:
        self.records_path.parent.mkdir(parents=True, exist_ok=True)
        llm = make_llm(self.provider, self.model)
        all_rows: list[dict] = []
        ctx = self.mlflow.start_run(run_name=self.run_id) if self.mlflow else None
        try:
            if self.mlflow:
                self.mlflow.log_params(
                    {"configs": ",".join(self.configs), "model": llm.model, "provider": self.provider, "episodes": len(episodes), "tag": self.tag}
                )
            for i, ep in enumerate(episodes, 1):
                print(f"[{time.strftime('%H:%M:%S')}] episode {i}/{len(episodes)} {ep}", flush=True)
                try:
                    staged = self.stage_episode(ep)
                    print(f"  fault traffic: {staged['traffic_fault']}", flush=True)
                    all_rows += asyncio.run(self.investigate_episode(ep, staged, llm))
                except Exception as exc:
                    print(f"  episode failed: {type(exc).__name__}: {exc}", flush=True)
                    traceback.print_exc()
                finally:
                    print(f"  reset: {self.fi.reset_environment()}", flush=True)
            if self.mlflow and all_rows:
                from incidentlens.evaluation.report import aggregate

                for row in aggregate(all_rows):
                    prefix = row["config"]
                    self.mlflow.log_metrics(
                        {f"{prefix}.{k}": float(v) for k, v in row.items() if isinstance(v, (int, float)) and v is not None}
                    )
        finally:
            if ctx:
                self.mlflow.end_run()
        return all_rows


def rescore(run_id: str, raw_root: Path | None = None, out_dir: Path | None = None) -> int:
    """Recompute every score of a run from its raw records with the current scoring code.

    Rewrites results/runs/<run_id>.jsonl (same record order), so that all runs are scored identically after a
    change to evaluation/scoring.py. Investigations are not re-run."""
    s = get_settings()
    raw_dir = (raw_root or s.data_dir / "eval_raw") / run_id
    path = (out_dir or s.results_dir / "runs") / f"{run_id}.jsonl"
    lines = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    for rec in lines:
        sc = rec["score"]
        raw_path = raw_dir / f"{sc['scenario']}_r{sc['rep']}_{sc['config']}.json"
        raw = json.loads(raw_path.read_text())
        new = score_investigation(raw["result"], sc["scenario"])
        rec["score"] = {**sc, **new}
        raw["score"] = rec["score"]
        raw_path.write_text(json.dumps(raw, default=str))
    path.write_text("".join(json.dumps(r, default=str) + "\n" for r in lines))
    return len(lines)


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scenarios", nargs="+", default=list(SCENARIOS))
    ap.add_argument("--configs", nargs="+", default=list(CONFIGS))
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--start-rep", type=int, default=0, help="continue an earlier benchmark with the next repetitions")
    ap.add_argument("--provider", default=None)
    ap.add_argument("--model", default=None)
    ap.add_argument("--tag", default="main")
    ap.add_argument("--settle", type=float, default=45)
    ap.add_argument("--baseline", type=float, default=50)
    ap.add_argument("--fault", type=float, default=70)
    ap.add_argument("--distractor-every", type=int, default=2)
    ap.add_argument("--no-mlflow", action="store_true")
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--rescore", metavar="RUN_ID", help="recompute the scores of an existing run from its raw records and exit")
    a = ap.parse_args()
    s = get_settings()
    out = a.out or s.results_dir
    if a.rescore:
        print(f"rescored {rescore(a.rescore, out_dir=out / 'runs')} investigations of {a.rescore}")
        return
    runner = BenchmarkRunner(a.configs, a.provider, a.model, out, a.settle, a.baseline, a.fault, a.tag, not a.no_mlflow)
    eps = plan_episodes(a.scenarios, a.reps, a.distractor_every, a.start_rep)
    print(f"benchmark {runner.run_id}: {len(eps)} episodes x {len(a.configs)} configs -> {runner.records_path}")
    rows = runner.run(eps)
    print(f"done: {len(rows)} investigations recorded in {runner.records_path}")


if __name__ == "__main__":
    main()
