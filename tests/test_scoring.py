from incidentlens.evaluation.report import _wilson, aggregate
from incidentlens.evaluation.scoring import build_corpus, is_grounded, score_investigation

OBS = [
    {"source": "get_application_logs", "rendered": 'ERROR shop-api "Timed out acquiring database connection during list_products" x212',
     "full": '{"exc_message": "QueuePool limit of size 5 overflow 5 reached, connection timed out, timeout 3.00"}'},
    {"source": "query_metrics", "rendered": "db_pool_checked_out: baseline 0.4 -> recent 10 (first anomaly T-70s)", "full": ""},
    {"source": "runbook", "rendered": "RB-002: QueuePool exhaustion is usually caused by connections leaked by a code path", "full": ""},
]


def _result(category, evidence, docs=("RB-002", "RB-008")):
    return {
        "report": {"incident_detected": category != "no_incident", "root_cause_category": category, "confidence": 0.7, "evidence": evidence},
        "observations": OBS,
        "rag_documents": [{"doc_id": d} for d in docs],
        "tool_calls": [{"ok": True, "llm_selected": False}, {"ok": False, "llm_selected": True}],
        "usage": {"total_tokens": 1000, "llm_calls": 3},
        "duration_s": 100.0,
        "status": "completed",
    }


def test_grounding_exact_fuzzy_and_numbers():
    corpus, toks = build_corpus(OBS)
    assert is_grounded("QueuePool limit of size 5 overflow 5 reached", corpus, toks)
    assert is_grounded("timed out acquiring database connection during list_products", corpus, toks)
    assert is_grounded("db_pool_checked_out recent 10", corpus, toks)
    assert not is_grounded("db_pool_checked_out recent 47", corpus, toks)  # wrong number
    assert not is_grounded("disk full on /var/lib/postgresql", corpus, toks)


def test_stitched_quote_from_two_sources_is_not_grounded():
    corpus, docs = build_corpus(OBS)
    # every word and number exists somewhere, but in two different tool outputs (a log line and a metric)
    stitched = "Timed out acquiring database connection during list_products, db_pool_checked_out recent 10 first anomaly T-70s"
    assert not is_grounded(stitched, corpus, docs)
    assert is_grounded("db_pool_checked_out recent 10 first anomaly T-70s", corpus, docs)


def test_runbook_text_does_not_count_as_telemetry_evidence():
    ev = [{"source": "logs", "finding": "leak", "quote": "connections leaked by a code path"},
          {"source": "runbook", "finding": "per RB-002", "quote": "connections leaked by a code path"}]
    s = score_investigation(_result("database_connection_pool_exhaustion", ev), "db_pool_exhaustion")
    assert [c["grounded"] for c in s["evidence_check"]] == [False, True]
    assert s["evidence_relevant"] == 0  # runbook quotes never count as relevant telemetry evidence


def test_score_fields():
    ev = [{"source": "logs", "finding": "pool", "quote": "QueuePool limit of size 5 overflow 5 reached"}]
    s = score_investigation(_result("database_connection_pool_exhaustion", ev), "db_pool_exhaustion")
    assert s["root_cause_correct"] and not s["false_positive"] and not s["missed_incident"]
    assert s["evidence_grounded"] == 1 and s["unsupported_claims"] == 0 and s["evidence_relevant"] == 1
    assert s["rag_hit"] and s["rag_rr"] == 1.0
    assert s["tool_success_rate"] == 0.5 and s["llm_selected_tool_calls"] == 1


def test_false_positive_on_healthy():
    s = score_investigation(_result("database_unavailable", []), "healthy")
    assert s["false_positive"] and not s["root_cause_correct"]
    s = score_investigation(_result("no_incident", [], docs=("REF-002",)), "healthy")
    assert s["root_cause_correct"] and not s["false_positive"]


def test_aggregate_and_wilson():
    rows = [score_investigation(_result("database_connection_pool_exhaustion", []), "db_pool_exhaustion") | {"config": "multi_agent"},
            score_investigation(_result("database_unavailable", []), "db_pool_exhaustion") | {"config": "multi_agent"},
            score_investigation(_result("no_incident", []), "healthy") | {"config": "multi_agent"}]
    agg = aggregate(rows)[0]
    assert agg["investigations"] == 3 and abs(agg["root_cause_accuracy"] - 2 / 3) < 1e-9
    assert agg["false_positive_rate"] == 0.0 and agg["fault_detection_rate"] == 1.0
    lo, hi = _wilson(2, 3)
    assert 0 < lo < 2 / 3 < hi < 1
    assert _wilson(0, 0) == (None, None)
