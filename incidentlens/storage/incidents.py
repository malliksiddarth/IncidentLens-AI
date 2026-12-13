"""SQLite store for completed investigations (incident history).

Contains only what the investigation produced (report, agent trace, metrics) plus
an optional operator-entered outcome. It never stores fault-injection labels.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path

from incidentlens.config import get_settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS investigations (
    id TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    window_start TEXT,
    window_end TEXT,
    config TEXT,
    provider TEXT,
    model TEXT,
    status TEXT,
    category TEXT,
    incident_detected INTEGER,
    summary TEXT,
    confidence REAL,
    duration_s REAL,
    tokens_in INTEGER,
    tokens_out INTEGER,
    report_json TEXT,
    trace_json TEXT,
    source TEXT,
    outcome TEXT DEFAULT 'unreviewed',
    outcome_notes TEXT
);
CREATE INDEX IF NOT EXISTS ix_inv_created ON investigations(created_at);
"""

_WORD = re.compile(r"[a-z0-9_]{3,}")


class IncidentStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path or get_settings().incident_db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def save(self, result: dict, source: str = "cli") -> str:
        report = result.get("report") or {}
        usage = result.get("usage") or {}
        with self._conn() as c:
            c.execute(
                """INSERT OR REPLACE INTO investigations
                (id, created_at, window_start, window_end, config, provider, model, status, category, incident_detected,
                 summary, confidence, duration_s, tokens_in, tokens_out, report_json, trace_json, source)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    result["investigation_id"],
                    result.get("started_at", time.time()),
                    result.get("window_start"),
                    result.get("window_end"),
                    result.get("config"),
                    result.get("provider"),
                    result.get("model"),
                    result.get("status"),
                    report.get("root_cause_category"),
                    int(bool(report.get("incident_detected"))),
                    report.get("root_cause_summary"),
                    report.get("confidence"),
                    result.get("duration_s"),
                    usage.get("prompt_tokens"),
                    usage.get("completion_tokens"),
                    json.dumps(report),
                    json.dumps({k: v for k, v in result.items() if k not in ("report", "observations")}, default=str),
                    source,
                ),
            )
        return result["investigation_id"]

    def set_outcome(self, inv_id: str, outcome: str, notes: str = "") -> None:
        with self._conn() as c:
            c.execute("UPDATE investigations SET outcome=?, outcome_notes=? WHERE id=?", (outcome, notes, inv_id))

    def list(self, limit: int = 100) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM investigations ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def get(self, inv_id: str) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM investigations WHERE id=?", (inv_id,)).fetchone()
        return dict(r) if r else None

    def get_result(self, inv_id: str) -> dict | None:
        """Rebuild the investigation result dict (as returned by ``investigate``) from a stored row."""
        r = self.get(inv_id)
        if not r:
            return None
        res = json.loads(r["trace_json"] or "{}")
        res.update(
            {
                "investigation_id": r["id"],
                "report": json.loads(r["report_json"] or "null"),
                "config": res.get("config") or r["config"],
                "provider": res.get("provider") or r["provider"],
                "model": res.get("model") or r["model"],
                "status": res.get("status") or r["status"],
                "duration_s": res.get("duration_s") or r["duration_s"],
                "window_start": res.get("window_start") or r["window_start"],
                "window_end": res.get("window_end") or r["window_end"],
                "outcome": r["outcome"],
                "outcome_notes": r["outcome_notes"],
                "source": r["source"],
                "created_at": r["created_at"],
            }
        )
        res.setdefault("usage", {"prompt_tokens": r["tokens_in"], "completion_tokens": r["tokens_out"],
                                 "total_tokens": (r["tokens_in"] or 0) + (r["tokens_out"] or 0)})
        return res

    def search(self, query: str, limit: int = 5) -> list[dict]:
        terms = set(_WORD.findall(query.lower()))
        scored = []
        for r in self.list(500):
            text = " ".join(str(r.get(k) or "") for k in ("category", "summary", "report_json")).lower()
            score = sum(1 for t in terms if t in text)
            if score:
                scored.append((score, r))
        scored.sort(key=lambda x: (-x[0], -x[1]["created_at"]))
        out = []
        for score, r in scored[:limit]:
            rep = json.loads(r["report_json"] or "{}")
            out.append(
                {
                    "investigation_id": r["id"],
                    "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(r["created_at"])),
                    "root_cause_category": r["category"],
                    "summary": (r["summary"] or "")[:300],
                    "outcome": r["outcome"],
                    "remediation": [s.get("action") for s in rep.get("remediation_steps", [])][:3],
                    "match_score": score,
                }
            )
        return out
