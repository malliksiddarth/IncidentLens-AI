"""Deployment tool for the shop's runtime configuration and releases.

Every change goes through here and is appended to the deployment history
(``data/deployments/deployments.jsonl``), which the MCP ``get_deployment_history``
tool exposes read-only — just like a CD system's audit log. Records describe
*what* changed (keys, versions, commit message) but carry no fault labels.
"""

from __future__ import annotations

import copy
import json
import uuid
from datetime import UTC, datetime
from typing import Any

from incidentlens.config import get_settings
from incidentlens.shop.runtime_config import DEFAULT_CONFIG, write_config_atomic


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _set_path(cfg: dict, dotted: str, value: Any) -> None:
    node = cfg
    parts = dotted.split(".")
    for p in parts[:-1]:
        node = node.setdefault(p, {})
    node[parts[-1]] = value


class DeploymentTool:
    def __init__(self) -> None:
        self.s = get_settings()
        self.history_dir = self.s.runtime_dir / "config_history"
        self.history_dir.mkdir(parents=True, exist_ok=True)
        self.s.deployments_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.s.runtime_config_path.exists():
            write_config_atomic(self.s.runtime_config_path, DEFAULT_CONFIG)

    # ------------------------------------------------------------ helpers ----
    def current_config(self) -> dict:
        return json.loads(self.s.runtime_config_path.read_text())

    def history(self, limit: int = 50) -> list[dict]:
        if not self.s.deployments_path.exists():
            return []
        lines = self.s.deployments_path.read_text().splitlines()
        return [json.loads(line) for line in lines[-limit:] if line.strip()]

    def _append(self, record: dict) -> dict:
        with open(self.s.deployments_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")
        return record

    def _next_version(self) -> str:
        today = datetime.now(UTC).strftime("%Y.%m.%d")
        n = 1 + sum(1 for r in self.history(1000) if str(r.get("version", "")).startswith(today))
        return f"{today}-{n}"

    # ------------------------------------------------------------ actions ----
    def deploy_config(self, changes: dict[str, Any], message: str, author: str, service: str = "shop-api") -> dict:
        cfg = self.current_config()
        prev_version = cfg.get("version")
        (self.history_dir / f"{prev_version}.json").write_text(json.dumps(cfg, indent=2))
        new_cfg = copy.deepcopy(cfg)
        for k, v in changes.items():
            _set_path(new_cfg, k, v)
        new_cfg["version"] = self._next_version()
        write_config_atomic(self.s.runtime_config_path, new_cfg)
        return self._append(
            {
                "id": f"dep-{uuid.uuid4().hex[:8]}",
                "timestamp": _now_iso(),
                "type": "config",
                "service": service,
                "version": new_cfg["version"],
                "previous_version": prev_version,
                "changed_keys": sorted(changes.keys()),
                "message": message,
                "author": author,
                "status": "succeeded",
            }
        )

    def rollback(self, message: str = "Roll back runtime configuration", author: str = "oncall-sre") -> dict | None:
        config_deploys = [r for r in self.history(1000) if r["type"] in ("config", "rollback")]
        if not config_deploys:
            return None
        last = config_deploys[-1]
        target = last.get("previous_version")
        snap = self.history_dir / f"{target}.json"
        if not snap.exists():
            return None
        cfg = self.current_config()
        (self.history_dir / f"{cfg.get('version')}.json").write_text(json.dumps(cfg, indent=2))
        restored = json.loads(snap.read_text())
        write_config_atomic(self.s.runtime_config_path, restored)
        return self._append(
            {
                "id": f"dep-{uuid.uuid4().hex[:8]}",
                "timestamp": _now_iso(),
                "type": "rollback",
                "service": last.get("service", "shop-api"),
                "version": restored.get("version"),
                "previous_version": cfg.get("version"),
                "changed_keys": last.get("changed_keys", []),
                "message": message,
                "author": author,
                "status": "succeeded",
            }
        )

    def record_release(self, service: str, version: str, previous_version: str, message: str, author: str) -> dict:
        """Record an application release that does not change runtime behaviour."""
        return self._append(
            {
                "id": f"dep-{uuid.uuid4().hex[:8]}",
                "timestamp": _now_iso(),
                "type": "release",
                "service": service,
                "version": version,
                "previous_version": previous_version,
                "changed_keys": [],
                "message": message,
                "author": author,
                "status": "succeeded",
            }
        )

    def reset_to_default(self) -> None:
        """Restore the baseline config without writing a history record (environment reset)."""
        write_config_atomic(self.s.runtime_config_path, DEFAULT_CONFIG)


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser(description="Runtime configuration deployment tool")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("history")
    sub.add_parser("show")
    rb = sub.add_parser("rollback")
    rb.add_argument("--message", default="Roll back runtime configuration")
    rb.add_argument("--author", default="oncall-sre")
    a = ap.parse_args()
    tool = DeploymentTool()
    if a.cmd == "history":
        for r in tool.history(20):
            print(json.dumps(r))
    elif a.cmd == "show":
        print(json.dumps(tool.current_config(), indent=2))
    else:
        print(json.dumps(tool.rollback(a.message, a.author), indent=2))


if __name__ == "__main__":
    main()
