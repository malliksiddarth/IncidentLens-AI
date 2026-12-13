"""Fault-injection ground-truth store.

Labels are written to ``data/ground_truth/`` and read only by the incident
simulator UI and the evaluation harness *after* an investigation finishes.
The MCP server, the agents and the RAG pipeline never import this module
(enforced by ``tests/test_isolation.py``), and the MCP file readers refuse any
path under ``data/ground_truth``.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from incidentlens.config import get_settings

# Scenario -> expected root-cause category of the investigation taxonomy.
SCENARIO_EXPECTED_CATEGORY = {
    "healthy": "no_incident",
    "db_outage": "database_unavailable",
    "db_pool_exhaustion": "database_connection_pool_exhaustion",
    "high_latency": "downstream_dependency_latency",
    "worker_failure": "background_worker_failure",
    "invalid_config": "configuration_error",
}


class GroundTruthStore:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root or get_settings().ground_truth_dir
        self.root.mkdir(parents=True, exist_ok=True)
        self.log_path = self.root / "injections.jsonl"
        self.active_path = self.root / "active_fault.json"

    def set_active(self, record: dict) -> None:
        self.active_path.write_text(json.dumps(record, indent=2))
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"event": "inject", **record}) + "\n")

    def get_active(self) -> dict | None:
        if not self.active_path.exists():
            return None
        try:
            return json.loads(self.active_path.read_text())
        except json.JSONDecodeError:
            return None

    def clear_active(self, outcome: dict | None = None) -> None:
        active = self.get_active()
        if active:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"event": "recover", "run_id": active.get("run_id"), "ts": time.time(), **(outcome or {})}) + "\n")
        self.active_path.unlink(missing_ok=True)

    def all_injections(self) -> list[dict]:
        if not self.log_path.exists():
            return []
        return [json.loads(x) for x in self.log_path.read_text().splitlines() if x.strip()]
