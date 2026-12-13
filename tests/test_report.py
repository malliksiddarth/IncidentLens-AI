import json

from incidentlens.evaluation.report import build, load_records
from incidentlens.evaluation.runner import plan_episodes
from incidentlens.evaluation.scoring import score_investigation


def test_plan_rotates_traffic_and_distractors():
    eps = plan_episodes(["healthy", "db_outage", "high_latency"], reps=3)
    assert len(eps) == 9
    by_sc = {}
    for e in eps:
        by_sc.setdefault(e["scenario"], []).append(e["traffic"])
    assert all(len(set(v)) == 3 for v in by_sc.values())  # each scenario sees low, medium and high traffic
    assert [e["distractor_deploy"] for e in eps if e["scenario"] == "healthy"] == [False, True, False]
    cont = plan_episodes(["healthy"], reps=1, start_rep=2)
    assert cont[0]["rep"] == 2 and cont[0]["seed"] == eps[6]["seed"]  # continuation reproduces the same seeds


def test_build_writes_all_outputs(tmp_path):
    rows = []
    for cfg in ("single_llm_telemetry", "multi_agent"):
        for sc, pred in (("healthy", "no_incident"), ("db_outage", "database_unavailable")):
            res = {"report": {"incident_detected": pred != "no_incident", "root_cause_category": pred, "confidence": 0.6, "evidence": []},
                   "observations": [], "rag_documents": [], "tool_calls": [], "usage": {"total_tokens": 10}, "duration_s": 5.0, "status": "completed"}
            score = score_investigation(res, sc) | {"config": cfg, "tag": "main", "model": "m", "traffic": "low", "rep": 0}
            rows.append({"score": score, "result": {}})
    runs = tmp_path / "runs"
    runs.mkdir()
    f = runs / "main-x.jsonl"
    f.write_text("\n".join(json.dumps(r) for r in rows))
    assert len(load_records([f])) == 4
    summary = build([f], tmp_path, make_charts=False)
    assert {r["config"] for r in summary["by_config"]} == {"single_llm_telemetry", "multi_agent"}
    assert all(r["root_cause_accuracy"] == 1.0 for r in summary["by_config"])
    for name in ("benchmark_runs.csv", "benchmark_summary.csv", "benchmark_summary.json", "EVALUATION_REPORT.md"):
        assert (tmp_path / name).exists(), name
    assert "Root-cause accuracy" in (tmp_path / "EVALUATION_REPORT.md").read_text()


def test_rescore_recomputes_scores_from_raw_records(tmp_path):
    from incidentlens.evaluation.runner import rescore

    result = {
        "report": {"incident_detected": True, "root_cause_category": "database_unavailable", "confidence": 0.8,
                   "evidence": [{"source": "metrics", "finding": "alert", "quote": "ShopDatabaseHealthCheckFailing firing"}]},
        "observations": [{"agent": "a", "source": "metrics", "rendered": "active alerts: ShopDatabaseHealthCheckFailing firing", "full": ""}],
        "tool_calls": [], "rag_documents": [], "usage": {}, "status": "completed", "duration_s": 1.0,
    }
    stale = {"scenario": "db_outage", "rep": 0, "config": "multi_agent", "tag": "main", "evidence_relevant": 0, "root_cause_correct": False}
    (tmp_path / "raw" / "r1").mkdir(parents=True)
    (tmp_path / "raw" / "r1" / "db_outage_r0_multi_agent.json").write_text(json.dumps({"episode": {}, "score": stale, "result": result}))
    (tmp_path / "runs").mkdir()
    (tmp_path / "runs" / "r1.jsonl").write_text(json.dumps({"score": stale, "result": {}}) + "\n")
    assert rescore("r1", raw_root=tmp_path / "raw", out_dir=tmp_path / "runs") == 1
    sc = json.loads((tmp_path / "runs" / "r1.jsonl").read_text())["score"]
    assert sc["root_cause_correct"] is True and sc["evidence_grounded"] == 1 and sc["evidence_relevant"] == 1
    assert sc["tag"] == "main"  # run metadata is kept
