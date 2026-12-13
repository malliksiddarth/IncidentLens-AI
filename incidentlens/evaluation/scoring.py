"""Scoring of a single investigation against the fault-injection ground truth.

Metrics (per investigation):
  * root_cause_correct     predicted category == expected category for the injected scenario
  * false_positive         healthy scenario but an incident was reported
  * missed_incident        fault injected but the report says no incident
  * evidence_grounded      evidence quote found in the tool outputs the LLM was actually shown
                           (normalised substring match, or >=80% token coverage with all numbers present)
  * unsupported_claims     evidence items that are NOT grounded
  * evidence_relevant      grounded evidence that also matches the scenario's signal patterns
                           (transparent regexes below; defined only for fault scenarios)
  * rag_hit / rag_rr       expected runbook among retrieved documents / reciprocal rank
  * tool_success_rate      successful MCP calls / MCP calls
"""

from __future__ import annotations

import re

from incidentlens.environment.ground_truth import SCENARIO_EXPECTED_CATEGORY

EXPECTED_RUNBOOK = {
    "db_outage": "RB-001",
    "db_pool_exhaustion": "RB-002",
    "high_latency": "RB-003",
    "worker_failure": "RB-004",
    "invalid_config": "RB-005",
    "healthy": "REF-002",
}

# Signal patterns that a *relevant* piece of evidence for each scenario would mention.
SIGNAL_PATTERNS = {
    "db_outage": r"connection refused|could not connect|operationalerror|reachable\W+false|db_health_check_up|shop_db_up|"
                 r"databasehealthcheckfailing|database (is )?(down|unavailable|unreachable)|failed to poll|5432",
    "db_pool_exhaustion": r"queuepool|pool limit|pool_timeout|timed out acquiring|timeouterror|idle in transaction|db_pool|"
                          r"checked.?out|pool (is )?exhaust|database busy",
    "high_latency": r"payment|gateway|authoriz|slow|latency|p95|duration|\b[1-9]\d{3}(\.\d+)?\s?ms",
    "worker_failure": r"order-worker|worker|keyerror|postal_code|crash|pending|backlog|heartbeat|shipping_label",
    "invalid_config": r"tax_rate|configuration|config_version|could not convert|valueerror|deploy|rollback|pricing|"
                      r"_compute_totals|2026\.\d\d\.\d\d-\d",
}

_WS = re.compile(r"\s+")
_TOK = re.compile(r"[a-z0-9_.%-]+")
_NUM = re.compile(r"\d+(?:\.\d+)?")


def _norm(s: str) -> str:
    s = s.lower().replace('\\"', '"').replace("\\n", " ")
    s = s.replace('"', "").replace("'", "")
    return _WS.sub(" ", s).strip()


KNOWLEDGE_SOURCES = {"runbook"}  # retrieved documentation, not telemetry


def build_corpus(observations: list[dict], include_knowledge: bool = False) -> tuple[str, list[tuple[str, set[str]]]]:
    """Normalised text of everything the configuration received from its tools, whole and per tool output.

    Telemetry evidence is checked against telemetry observations only, so copying a sentence from
    a runbook does not count as evidence that something happened."""
    docs = []
    for o in observations:
        if include_knowledge or o.get("source") not in KNOWLEDGE_SOURCES:
            text = _norm(o.get("rendered", "") + " " + o.get("full", ""))
            docs.append((text, set(_TOK.findall(text))))
    return " ".join(t for t, _ in docs), docs


def is_grounded(quote: str, corpus: str, docs: list[tuple[str, set[str]]]) -> bool:
    """A quote is grounded if it appears verbatim (normalised) in the tool outputs, or if one single tool output
    contains at least 80% of its words and every number in it. Requiring one output stops quotes stitched together
    from unrelated sources (a log line plus a metric value) from passing."""
    q = _norm(quote or "")
    if len(q) < 3:
        return False
    if q in corpus:
        return True
    qt = [t for t in _TOK.findall(q) if len(t) >= 3]
    if not qt:
        return False
    nums = _NUM.findall(q)
    return any(sum(t in tokens for t in qt) / len(qt) >= 0.8 and all(n in text for n in nums) for text, tokens in docs)


def score_investigation(result: dict, scenario: str) -> dict:
    expected = SCENARIO_EXPECTED_CATEGORY[scenario]
    report = result.get("report") or {}
    predicted = report.get("root_cause_category") or "missing"
    detected = bool(report.get("incident_detected")) and predicted != "no_incident"
    obs = result.get("observations", [])
    corpus, docs = build_corpus(obs)
    kcorpus, kdocs = build_corpus(obs, include_knowledge=True)
    evidence = report.get("evidence") or []
    grounded_flags = [
        is_grounded(e.get("quote", ""), kcorpus, kdocs) if e.get("source") == "runbook" else is_grounded(e.get("quote", ""), corpus, docs)
        for e in evidence
    ]
    pattern = SIGNAL_PATTERNS.get(scenario)
    relevant = 0
    if pattern:
        rx = re.compile(pattern, re.I)
        relevant = sum(
            1
            for e, g in zip(evidence, grounded_flags)
            if g and e.get("source") != "runbook" and rx.search(f"{e.get('finding', '')} {e.get('quote', '')}")
        )
    n_ev = len(evidence)
    docs = [d.get("doc_id") for d in result.get("rag_documents", [])]
    uniq_docs = list(dict.fromkeys(docs))
    exp_rb = EXPECTED_RUNBOOK[scenario]
    rr = 0.0
    if exp_rb in uniq_docs:
        rr = 1.0 / (uniq_docs.index(exp_rb) + 1)
    calls = result.get("tool_calls", [])
    ok_calls = sum(1 for c in calls if c.get("ok"))
    usage = result.get("usage", {})
    return {
        "scenario": scenario,
        "expected_category": expected,
        "predicted_category": predicted,
        "incident_detected": detected,
        "root_cause_correct": predicted == expected,
        "false_positive": scenario == "healthy" and detected,
        "missed_incident": scenario != "healthy" and not detected,
        "confidence": report.get("confidence"),
        "evidence_items": n_ev,
        "evidence_grounded": sum(grounded_flags),
        "unsupported_claims": n_ev - sum(grounded_flags),
        "evidence_grounded_rate": (sum(grounded_flags) / n_ev) if n_ev else None,
        "evidence_relevant": relevant if pattern else None,
        "evidence_relevant_rate": (relevant / n_ev) if (pattern and n_ev) else None,
        "rag_docs": len(uniq_docs),
        "rag_hit": (exp_rb in uniq_docs) if uniq_docs else None,
        "rag_rr": rr if uniq_docs else None,
        "tool_calls": len(calls),
        "tool_calls_ok": ok_calls,
        "tool_success_rate": (ok_calls / len(calls)) if calls else None,
        "llm_selected_tool_calls": sum(1 for c in calls if c.get("llm_selected")),
        "duration_s": result.get("duration_s"),
        "evidence_check": [
            {"source": e.get("source"), "quote": (e.get("quote") or "")[:160], "grounded": g} for e, g in zip(evidence, grounded_flags)
        ],
        "status": result.get("status"),
        "llm_calls": usage.get("llm_calls"),
        "failed_llm_calls": usage.get("failed_llm_calls"),
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
        "total_tokens": usage.get("total_tokens"),
        "cost_usd": usage.get("cost_usd"),
    }
