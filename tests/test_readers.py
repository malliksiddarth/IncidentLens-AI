import json
from datetime import UTC, datetime, timedelta

import pytest

from incidentlens.config import get_settings
from incidentlens.telemetry.readers import LogStore, _read_jsonl_window, message_template, rel, summarize_series, to_iso

END = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)


def _write_logs(path, n_info=20, n_err=5):
    lines = []
    for i in range(n_info):
        ts = to_iso(END - timedelta(seconds=200 - i * 5))
        lines.append({"ts": ts, "level": "INFO", "service": "shop-api", "message": f"GET /products -> 200 in {10 + i} ms"})
    for i in range(n_err):
        ts = to_iso(END - timedelta(seconds=60 - i * 10))
        lines.append({"ts": ts, "level": "ERROR", "service": "shop-api", "message": f"Timed out acquiring database connection during list_products after {3000 + i} ms",
                      "exc_type": "TimeoutError", "exc_message": "QueuePool limit of size 5 overflow 5 reached"})
    (path / "shop-api.jsonl").write_text("\n".join(json.dumps(x) for x in sorted(lines, key=lambda r: r["ts"])) + "\n")


def test_message_template_groups_variable_parts():
    a = message_template("GET /orders/123 -> 200 in 45.2 ms")
    b = message_template("GET /orders/987 -> 200 in 3.1 ms")
    assert a == b and "<n>" in a


def test_rel_offsets():
    assert rel(to_iso(END - timedelta(seconds=95)), END) == "T-95s"
    assert rel(to_iso(END + timedelta(seconds=5)), END) == "T+5s"


def test_log_summary_groups_patterns(tmp_path):
    _write_logs(tmp_path)
    store = LogStore(tmp_path)
    s = store.summarize(END - timedelta(minutes=5), END, min_level="WARNING")
    assert s["total_matched"] == 5 and s["by_level"] == {"ERROR": 5}
    p = s["patterns"][0]
    assert p["count"] == 5 and p["exception_type"] == "TimeoutError" and p["first_seen_rel"] == "T-60s"
    assert store.query(END - timedelta(minutes=5), END, min_level="INFO", search="queuepool")[0]["level"] == "ERROR"


def test_window_filtering(tmp_path):
    _write_logs(tmp_path)
    recs = LogStore(tmp_path).query(END - timedelta(seconds=30), END, min_level="DEBUG")
    assert all(r["ts"] >= to_iso(END - timedelta(seconds=30)) for r in recs) and len(recs) == 2  # errors at T-30s and T-20s


def test_series_anomaly_detection():
    t0 = END.timestamp() - 300
    pts = [(t0 + i * 10, 0.01) for i in range(18)] + [(t0 + 180 + i * 10, 0.8) for i in range(12)]
    s = summarize_series(pts, END)
    assert s["baseline_avg"] == pytest.approx(0.01) and s["recent_avg"] == pytest.approx(0.8)
    assert s["first_anomalous_rel"] == "T-120s"
    flat = summarize_series([(t0 + i * 10, 5.0) for i in range(30)], END)
    assert flat["first_anomalous_at"] is None


def test_readers_refuse_ground_truth_files():
    gt = get_settings().ground_truth_dir
    with pytest.raises(PermissionError):
        _read_jsonl_window([gt / "injections.jsonl"], "", "z", "ts")


def test_clean_text_strips_library_boilerplate():
    from incidentlens.telemetry.readers import clean_text

    raw = "QueuePool limit of size 5 overflow 5 reached, connection timed out, timeout 3.00 (Background on this error at: https://sqlalche.me/e/21/3o7r)"
    assert clean_text(raw) == "QueuePool limit of size 5 overflow 5 reached, connection timed out, timeout 3.00"
    assert clean_text("line one\n\tline two\\nthree") == "line one line two three"
    assert len(clean_text("x" * 1000, 50)) == 50 and clean_text(None) == ""


def test_anomaly_respects_unit_floor_and_direction():
    from incidentlens.telemetry.readers import METRIC_CATALOG

    t0 = END.timestamp() - 300
    # healthy order age jitters between 0 and 0.7 s: not an anomaly once the floor is in seconds
    age = [(t0 + i * 10, 0.0) for i in range(12)] + [(t0 + 120 + i * 10, 0.1 * (i % 8)) for i in range(18)]
    spec = METRIC_CATALOG["oldest_pending_order_age"]
    assert summarize_series(age, END)["first_anomalous_at"] is not None  # the generic 0.05 floor flags it
    assert summarize_series(age, END, min_change=spec["min_change"], worse=spec["worse"])["first_anomalous_at"] is None
    # more worker throughput (more traffic) is not a problem; a drop to zero is
    spec = METRIC_CATALOG["worker_throughput"]
    up = [(t0 + i * 10, 0.3) for i in range(12)] + [(t0 + 120 + i * 10, 0.9) for i in range(18)]
    down = [(t0 + i * 10, 0.5) for i in range(12)] + [(t0 + 120 + i * 10, 0.0) for i in range(18)]
    assert summarize_series(up, END, min_change=spec["min_change"], worse=spec["worse"])["first_anomalous_at"] is None
    assert summarize_series(down, END, min_change=spec["min_change"], worse=spec["worse"])["first_anomalous_rel"] == "T-180s"
    assert all({"min_change", "worse"} <= set(v) for v in METRIC_CATALOG.values())
