"""Realistic traffic generator for the shop API.

Open-loop Poisson arrivals with a browsing/checkout mix, a little client-side
noise (404s, validation errors, declined cards) and bounded concurrency.

CLI: ``python -m incidentlens.environment.traffic --rps 5 --duration 60``
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import statistics
import threading
import time
from collections import Counter
from dataclasses import dataclass, field

import httpx

from incidentlens.config import get_settings

CATEGORIES = ["electronics", "home", "outdoors", "books", "toys", "fashion", "beauty", "grocery"]
PROFILES = {"low": 2.0, "medium": 5.0, "high": 9.0}


@dataclass
class TrafficStats:
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    total: int = 0
    by_status: Counter = field(default_factory=Counter)
    by_action: Counter = field(default_factory=Counter)
    latencies_ms: list[float] = field(default_factory=list)

    def summary(self) -> dict:
        lat = sorted(self.latencies_ms)
        p95 = lat[int(0.95 * (len(lat) - 1))] if lat else None
        errors = sum(v for k, v in self.by_status.items() if k == "error" or (k.isdigit() and int(k) >= 500))
        return {
            "requests": self.total,
            "duration_s": round((self.finished_at or time.time()) - self.started_at, 1),
            "by_status": dict(self.by_status),
            "by_action": dict(self.by_action),
            "error_ratio": round(errors / self.total, 3) if self.total else 0.0,
            "latency_ms_p50": round(statistics.median(lat), 1) if lat else None,
            "latency_ms_p95": round(p95, 1) if p95 is not None else None,
        }


class TrafficGenerator:
    def __init__(self, rps: float = 5.0, seed: int | None = None, max_concurrency: int = 32, base_url: str | None = None):
        s = get_settings()
        self.base_url = base_url or s.shop_api_url
        self.rps = rps
        self.rng = random.Random(seed)
        self.max_concurrency = max_concurrency
        self.n_products = s.seed_products
        self.n_customers = s.seed_customers
        self.stats = TrafficStats()
        self.stop_event = threading.Event()
        self._recent_orders: list[int] = []
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------- actions ----
    def _pick(self) -> tuple[str, str, str, dict | None]:
        r = self.rng.random()
        if r < 0.45:
            cat = self.rng.choice(CATEGORIES + [None, None])
            return "browse", "GET", "/products" + (f"?category={cat}" if cat else ""), None
        if r < 0.70:
            pid = self.rng.randint(1, self.n_products) if self.rng.random() > 0.03 else 99999
            return "product", "GET", f"/products/{pid}", None
        if r < 0.90:
            items = [
                {"product_id": self.rng.randint(1, self.n_products), "quantity": self.rng.randint(1, 2)}
                for _ in range(self.rng.randint(1, 3))
            ]
            token = "tok_decline_card" if self.rng.random() < 0.02 else f"tok_{self.rng.choice(['visa', 'mc', 'amex'])}_{self.rng.randint(1000, 9999)}"
            body = {
                "customer_id": self.rng.randint(1, self.n_customers),
                "items": items,
                "card_token": token,
                "shipping_address": {
                    "street": f"{self.rng.randint(1, 999)} Market St",
                    "city": self.rng.choice(["Austin", "Berlin", "Toronto", "Leeds", "Pune", "Lyon"]),
                    "postal_code": f"{self.rng.randint(10000, 99999)}",
                    "country": self.rng.choice(["US", "DE", "CA", "GB", "IN", "FR"]),
                },
            }
            return "checkout", "POST", "/orders", body
        if r < 0.98:
            oid = self.rng.choice(self._recent_orders) if self._recent_orders else self.rng.randint(1, 1500)
            return "order_status", "GET", f"/orders/{oid}", None
        return "bad_request", "POST", "/orders", {"customer_id": 1, "items": [], "card_token": "x"}

    async def _one(self, client: httpx.AsyncClient, sem: asyncio.Semaphore) -> None:
        action, method, path, body = self._pick()
        async with sem:
            t0 = time.perf_counter()
            try:
                resp = await client.request(method, path, json=body)
                status = str(resp.status_code)
                if action == "checkout" and resp.status_code == 201:
                    self._recent_orders.append(resp.json().get("order_id"))
                    self._recent_orders = self._recent_orders[-200:]
            except httpx.HTTPError:
                status = "error"
            self.stats.latencies_ms.append((time.perf_counter() - t0) * 1000)
            self.stats.total += 1
            self.stats.by_status[status] += 1
            self.stats.by_action[action] += 1

    async def _run(self, duration_s: float) -> None:
        sem = asyncio.Semaphore(self.max_concurrency)
        deadline = time.time() + duration_s
        tasks: set[asyncio.Task] = set()
        limits = httpx.Limits(max_connections=self.max_concurrency, max_keepalive_connections=self.max_concurrency)
        async with httpx.AsyncClient(base_url=self.base_url, timeout=15.0, limits=limits) as client:
            while time.time() < deadline and not self.stop_event.is_set():
                t = asyncio.create_task(self._one(client, sem))
                tasks.add(t)
                t.add_done_callback(tasks.discard)
                await asyncio.sleep(self.rng.expovariate(self.rps))
            if tasks:
                await asyncio.wait(tasks, timeout=20)
        self.stats.finished_at = time.time()

    # ------------------------------------------------------------------ api ----
    def run(self, duration_s: float) -> dict:
        asyncio.run(self._run(duration_s))
        return self.stats.summary()

    def start_background(self, duration_s: float = 3600) -> threading.Thread:
        self._thread = threading.Thread(target=self.run, args=(duration_s,), daemon=True, name="traffic")
        self._thread.start()
        return self._thread

    def stop(self, wait: bool = True) -> dict:
        self.stop_event.set()
        if wait and self._thread:
            self._thread.join(timeout=30)
        return self.stats.summary()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rps", type=float, default=5.0)
    ap.add_argument("--duration", type=float, default=60.0)
    ap.add_argument("--seed", type=int, default=None)
    a = ap.parse_args()
    print(json.dumps(TrafficGenerator(rps=a.rps, seed=a.seed).run(a.duration), indent=2))


if __name__ == "__main__":
    main()
