"""Controlled fault injection and recovery for the six test scenarios.

Every fault produces *genuine* failures in the running system:

==================  ==========================================================
healthy             nothing injected (optionally a harmless deployment)
db_outage           the PostgreSQL container is stopped
db_pool_exhaustion  the checkout path leaks pooled connections (chaos hook)
high_latency        the external payment gateway adds 1.8-3.2 s of latency
worker_failure      a malformed partner-import order crashes the worker
invalid_config      a config deployment sets ``pricing.tax_rate`` to ``"8%"``
==================  ==========================================================

``reset_environment()`` restores a healthy baseline from any state.
"""

from __future__ import annotations

import json
import random
import time
import uuid
from dataclasses import dataclass

import httpx
import psycopg2

from incidentlens.config import get_settings
from incidentlens.environment.deploy import DeploymentTool
from incidentlens.environment.ground_truth import SCENARIO_EXPECTED_CATEGORY, GroundTruthStore
from incidentlens.environment.services import DatabaseController, ServiceManager


@dataclass(frozen=True)
class ScenarioSpec:
    key: str
    title: str
    description: str


SCENARIOS: dict[str, ScenarioSpec] = {
    "healthy": ScenarioSpec("healthy", "Healthy baseline", "No fault. Normal traffic, possibly a harmless deployment."),
    "db_outage": ScenarioSpec("db_outage", "Database outage", "Stops the PostgreSQL container."),
    "db_pool_exhaustion": ScenarioSpec(
        "db_pool_exhaustion", "DB connection pool exhaustion", "Checkout path leaks pooled connections until the pool is exhausted."
    ),
    "high_latency": ScenarioSpec("high_latency", "High API latency", "Payment gateway responds 1.8-3.2 s slower."),
    "worker_failure": ScenarioSpec("worker_failure", "Background worker failure", "A malformed order crashes the order worker."),
    "invalid_config": ScenarioSpec("invalid_config", "Invalid configuration", "Deploys a config with a malformed tax rate."),
}

BENIGN_DEPLOYS = [
    ({"features.recommendations_v2": True}, "Enable recommendations_v2 for catalog pages"),
    ({"catalog.page_size": 30}, "Increase default catalog page size to 30"),
    ({"orders.max_quantity_per_item": 6}, "Allow up to 6 units per line item"),
]
BAD_CONFIG_MESSAGES = [
    "Update pricing configuration for Q1 tax changes",
    "Align tax configuration with finance team spreadsheet",
    "Pricing config refresh for holiday campaign",
]


class FaultInjector:
    def __init__(self) -> None:
        self.s = get_settings()
        self.services = ServiceManager()
        self.db = DatabaseController()
        self.deploy = DeploymentTool()
        self.gt = GroundTruthStore()

    # --------------------------------------------------------- primitives ----
    def _chaos(self, enabled: bool) -> dict:
        r = httpx.post(
            f"{self.s.shop_api_url}/internal/chaos",
            json={"stock_snapshot_legacy": enabled},
            headers={"x-chaos-token": self.s.chaos_token},
            timeout=10,
        )
        r.raise_for_status()
        return r.json()

    def _gateway_latency(self, extra_ms: float, jitter_ms: float = 0.0) -> None:
        r = httpx.post(
            f"{self.s.payment_gateway_url}/__admin/latency",
            json={"extra_latency_ms": extra_ms, "jitter_ms": jitter_ms},
            headers={"x-admin-token": self.s.chaos_token},
            timeout=10,
        )
        r.raise_for_status()

    def _insert_poison_order(self, rng: random.Random) -> int:
        conn = psycopg2.connect(self.s.monitor_dsn)
        try:
            with conn, conn.cursor() as cur:
                cur.execute("SELECT id, price FROM products ORDER BY random() LIMIT 1")
                pid, price = cur.fetchone()
                addr = {"street": f"{rng.randint(1, 900)} Harbour Rd", "city": "Rotterdam", "zip": "3011 AA", "country": "NL"}
                cur.execute(
                    "INSERT INTO orders (customer_id, status, subtotal, tax, shipping, total, currency, shipping_address,"
                    " payment_auth_id, source, attempts, created_at) VALUES (%s,'pending',%s,0,0,%s,'EUR',%s,%s,"
                    "'partner-import',0, now()) RETURNING id",
                    (rng.randint(1, self.s.seed_customers), price, price, json.dumps(addr), f"auth_{uuid.uuid4().hex[:12]}"),
                )
                oid = cur.fetchone()[0]
                cur.execute(
                    "INSERT INTO order_items (order_id, product_id, quantity, unit_price) VALUES (%s,%s,1,%s)",
                    (oid, pid, price),
                )
            return oid
        finally:
            conn.close()

    def _quarantine_malformed_orders(self) -> int:
        if not self.db.is_ready():
            return 0
        conn = psycopg2.connect(self.s.monitor_dsn)
        try:
            with conn, conn.cursor() as cur:
                cur.execute(
                    "UPDATE orders SET status='failed' WHERE status IN ('pending','processing') "
                    "AND NOT (shipping_address::jsonb ? 'postal_code')"
                )
                return cur.rowcount
        finally:
            conn.close()

    # ------------------------------------------------------------ inject ----
    def benign_deploy(self, rng: random.Random) -> dict:
        changes, msg = rng.choice(BENIGN_DEPLOYS)
        return self.deploy.deploy_config(changes, msg, author=rng.choice(["alice.ops", "ravi.dev", "mei.sre"]))

    def inject(self, scenario: str, seed: int | None = None, distractor_deploy: bool = False) -> dict:
        if scenario not in SCENARIOS:
            raise ValueError(f"unknown scenario {scenario}")
        rng = random.Random(seed)
        run_id = uuid.uuid4().hex[:12]
        details: dict = {}
        if distractor_deploy:
            details["distractor_deployment"] = self.benign_deploy(rng)["id"]
            time.sleep(2)
        if scenario == "db_outage":
            self.db.stop()
        elif scenario == "db_pool_exhaustion":
            details["chaos"] = self._chaos(True)
        elif scenario == "high_latency":
            extra = rng.uniform(1800, 3200)
            details["extra_latency_ms"] = round(extra)
            self._gateway_latency(extra, jitter_ms=500)
        elif scenario == "worker_failure":
            details["poison_order_id"] = self._insert_poison_order(rng)
        elif scenario == "invalid_config":
            rec = self.deploy.deploy_config(
                {"pricing.tax_rate": rng.choice(["8%", "eight_percent", "0,08"])},
                rng.choice(BAD_CONFIG_MESSAGES),
                author=rng.choice(["jordan.fin", "sam.dev"]),
            )
            details["deployment_id"] = rec["id"]
        record = {
            "run_id": run_id,
            "scenario": scenario,
            "expected_category": SCENARIO_EXPECTED_CATEGORY[scenario],
            "injected_at": time.time(),
            "seed": seed,
            "details": details,
        }
        self.gt.set_active(record)
        return record

    # ----------------------------------------------------------- recover ----
    def reset_environment(self) -> dict:
        """Bring every component back to a healthy baseline, whatever the current state."""
        actions: list[str] = []
        active = self.gt.get_active()
        # 1. database
        if not self.db.is_ready():
            self.db.start()
            actions.append("started postgres" if self.db.wait_ready(90) else "postgres did not become ready")
        # 2. core services
        for name in ("payment-gateway", "shop-api"):
            if not self.services.is_running(name):
                self.services.start(name)
                actions.append(f"started {name}")
        self.services.wait_http(f"{self.s.shop_api_url}/health", 30)
        self.services.wait_http(f"{self.s.payment_gateway_url}/healthz", 30)
        # 3. chaos hooks off
        try:
            released = self._chaos(False).get("released", 0)
            if released:
                actions.append(f"released {released} leaked connections")
        except httpx.HTTPError as exc:
            actions.append(f"chaos reset failed: {exc}")
        try:
            self._gateway_latency(0, 0)
        except httpx.HTTPError as exc:
            actions.append(f"gateway reset failed: {exc}")
        # 4. configuration
        try:
            float(self.deploy.current_config()["pricing"]["tax_rate"])
        except (ValueError, TypeError, KeyError):
            rb = self.deploy.rollback(message="Roll back pricing configuration (checkout failures)")
            if rb is None:
                self.deploy.reset_to_default()
            actions.append("rolled back invalid configuration")
        # 5. poison messages + worker
        q = self._quarantine_malformed_orders()
        if q:
            actions.append(f"quarantined {q} malformed orders")
        if not self.services.is_running("order-worker"):
            self.services.start("order-worker")
            actions.append("restarted order-worker")
        self.gt.clear_active({"actions": actions})
        return {"recovered": active.get("scenario") if active else None, "actions": actions}


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["inject", "reset"])
    ap.add_argument("scenario", nargs="?")
    ap.add_argument("--seed", type=int)
    a = ap.parse_args()
    fi = FaultInjector()
    if a.action == "inject":
        print(json.dumps(fi.inject(a.scenario, seed=a.seed), indent=2, default=str))
    else:
        print(json.dumps(fi.reset_environment(), indent=2))


if __name__ == "__main__":
    main()
