"""Standalone retrieval benchmark for the runbook RAG index.

Each labeled query is phrased the way an agent (or engineer) would describe a symptom, using
wording that appears in real telemetry rather than in the runbook titles.  ``relevant`` lists
the documents a reviewer would consider a correct answer; the first entry is the primary one.

Metrics: hit@1, hit@3, hit@k (k = top_k), MRR over unique documents, and query latency.
Run:  python -m incidentlens.evaluation.rag_benchmark
"""

from __future__ import annotations

import json
import statistics
import time
from pathlib import Path

LABELED_QUERIES: list[dict] = [
    {"q": "QueuePool limit of size 5 overflow 5 reached, connection timed out", "relevant": ["RB-002", "REF-003"]},
    {"q": "Timed out acquiring database connection during list_products, 503 database busy", "relevant": ["RB-002"]},
    {"q": "many postgres sessions idle in transaction from shop-api holding connections", "relevant": ["RB-002", "REF-004", "RB-009"]},
    {"q": "connection refused to postgres port 5432, database health check failed OperationalError", "relevant": ["RB-001"]},
    {"q": "shop_db_up is 0 and every endpoint returns 503", "relevant": ["RB-001", "RB-007"]},
    {"q": "order worker cannot poll the order queue, database unreachable", "relevant": ["RB-001", "RB-004"]},
    {"q": "Slow payment gateway response: 2400 ms (threshold 1000 ms)", "relevant": ["RB-003"]},
    {"q": "POST /orders p95 latency 3 seconds while product pages are fast", "relevant": ["RB-003", "RB-008"]},
    {"q": "payment.authorize span dominates checkout trace duration", "relevant": ["RB-003", "RB-008"]},
    {"q": "Order worker crashed with unhandled exception KeyError 'postal_code' in build_shipping_label", "relevant": ["RB-004"]},
    {"q": "orders pending keeps growing and worker heartbeat is stale", "relevant": ["RB-004", "RB-012"]},
    {"q": "worker_up target down, order backlog increasing", "relevant": ["RB-004", "RB-012"]},
    {"q": "ValueError could not convert string to float: 'eight_percent' in _compute_totals", "relevant": ["RB-005"]},
    {"q": "500 errors on checkout began right after Runtime configuration reloaded with new config_version", "relevant": ["RB-005", "RB-006"]},
    {"q": "how do I roll back a bad runtime configuration deployment", "relevant": ["RB-006", "RB-005"]},
    {"q": "error rate above 5 percent, where do I start triage", "relevant": ["RB-007"]},
    {"q": "p95 latency regression across all routes, which signals to check first", "relevant": ["RB-008"]},
    {"q": "queries waiting on locks, long running transaction blocking updates", "relevant": ["RB-009", "REF-004"]},
    {"q": "CPU and memory saturation on the host causing slow responses everywhere", "relevant": ["RB-010"]},
    {"q": "intermittent connection resets and DNS failures between services", "relevant": ["RB-011"]},
    {"q": "oldest pending order age is high but worker is running", "relevant": ["RB-012", "RB-004"]},
    {"q": "is a 2% rate of 404 and 422 responses normal background noise", "relevant": ["REF-002"]},
    {"q": "which components does the shop platform consist of and how do they talk", "relevant": ["REF-001"]},
    {"q": "how to compute p95 from prometheus histogram buckets", "relevant": ["REF-005"]},
    {"q": "pool_size max_overflow pool_timeout semantics in SQLAlchemy", "relevant": ["REF-003", "RB-002"]},
    {"q": "declare severity and communicate status during an incident", "relevant": ["REF-006"]},
]


def run(top_k: int = 4, out_path: Path | None = None) -> dict:
    from incidentlens.agents.investigator import get_retriever

    retriever = get_retriever()
    retriever.search("warm-up query", k=1)  # load the embedding model before timing
    rows = []
    for item in LABELED_QUERIES:
        t0 = time.perf_counter()
        hits = retriever.search(item["q"], k=top_k * 2, max_per_doc=1)
        latency_ms = (time.perf_counter() - t0) * 1000
        docs = list(dict.fromkeys(h.doc_id for h in hits))[:top_k]
        rel = set(item["relevant"])
        first = next((i for i, d in enumerate(docs) if d in rel), None)
        rows.append(
            {
                "query": item["q"],
                "relevant": item["relevant"],
                "retrieved": docs,
                "top_score": round(hits[0].score, 4) if hits else None,
                "hit_at_1": bool(docs) and docs[0] in rel,
                "hit_at_3": any(d in rel for d in docs[:3]),
                f"hit_at_{top_k}": first is not None,
                "primary_at_1": bool(docs) and docs[0] == item["relevant"][0],
                "reciprocal_rank": 0.0 if first is None else 1.0 / (first + 1),
                "latency_ms": round(latency_ms, 1),
            }
        )
    n = len(rows)
    summary = {
        "queries": n,
        "top_k": top_k,
        "embedding_model": retriever.s.embedding_model,
        "hit_at_1": sum(r["hit_at_1"] for r in rows) / n,
        "hit_at_3": sum(r["hit_at_3"] for r in rows) / n,
        f"hit_at_{top_k}": sum(r[f"hit_at_{top_k}"] for r in rows) / n,
        "primary_doc_at_1": sum(r["primary_at_1"] for r in rows) / n,
        "mrr": sum(r["reciprocal_rank"] for r in rows) / n,
        "latency_ms_mean": statistics.mean(r["latency_ms"] for r in rows),
        "latency_ms_p95": sorted(r["latency_ms"] for r in rows)[max(0, int(0.95 * n) - 1)],
    }
    result = {"summary": summary, "queries": rows}
    if out_path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, indent=2))
    return result


if __name__ == "__main__":
    import argparse

    from incidentlens.config import get_settings

    ap = argparse.ArgumentParser()
    ap.add_argument("--top-k", type=int, default=4)
    ap.add_argument("--out", type=Path, default=get_settings().results_dir / "rag_benchmark.json")
    a = ap.parse_args()
    res = run(a.top_k, a.out)
    print(json.dumps(res["summary"], indent=2))
    for r in res["queries"]:
        mark = "OK " if r["hit_at_1"] else ("~  " if r["reciprocal_rank"] else "MISS")
        print(f"{mark} rr={r['reciprocal_rank']:.2f} {r['retrieved']} <- {r['query'][:70]}")
