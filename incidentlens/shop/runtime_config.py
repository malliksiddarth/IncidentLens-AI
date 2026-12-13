"""Hot-reloadable runtime configuration for the shop API.

The configuration lives in ``data/runtime/app_config.json`` and is changed only
through the deployment tool (``incidentlens.environment.deploy``), which also
records every change in the deployment history. The API re-reads the file when
its modification time changes, mirroring a config-map/feature-flag reload.

Note: values are intentionally *not* strictly validated on reload — as in many
real services, a malformed value surfaces later when the code path that uses it
runs (e.g. tax calculation at checkout).
"""

from __future__ import annotations

import copy
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "version": "2026.12.01-1",
    "pricing": {
        "tax_rate": 0.08,
        "currency": "USD",
        "free_shipping_threshold": 75.0,
        "shipping_flat_fee": 6.99,
    },
    "orders": {"max_items_per_order": 10, "max_quantity_per_item": 5},
    "catalog": {"page_size": 24},
    "payment": {"timeout_seconds": 5.0, "slow_call_threshold_ms": 1000},
    "features": {"recommendations_v2": False, "express_checkout": True},
}

log = logging.getLogger("shop.config")


def write_config_atomic(path: Path, cfg: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2))
    os.replace(tmp, path)


class RuntimeConfigStore:
    def __init__(self, path: Path, check_interval_s: float = 1.0):
        self.path = path
        self.check_interval_s = check_interval_s
        self._lock = threading.Lock()
        self._cfg: dict = copy.deepcopy(DEFAULT_CONFIG)
        self._mtime: float | None = None
        self._last_check = 0.0
        if not path.exists():
            write_config_atomic(path, DEFAULT_CONFIG)
        self._reload(force=True)

    def _reload(self, force: bool = False) -> None:
        try:
            mtime = self.path.stat().st_mtime
        except FileNotFoundError:
            return
        if not force and mtime == self._mtime:
            return
        try:
            cfg = json.loads(self.path.read_text())
        except json.JSONDecodeError as exc:
            log.error("Failed to parse runtime configuration file, keeping previous config: %s", exc)
            self._mtime = mtime
            return
        old_version = self._cfg.get("version")
        self._cfg = cfg
        self._mtime = mtime
        if not force or old_version != cfg.get("version"):
            log.info(
                "Runtime configuration reloaded",
                extra={"config_version": cfg.get("version"), "previous_version": old_version},
            )

    def get(self) -> dict:
        now = time.monotonic()
        if now - self._last_check >= self.check_interval_s:
            with self._lock:
                self._last_check = now
                self._reload()
        return self._cfg

    @property
    def version(self) -> str:
        return str(self.get().get("version", "unknown"))
