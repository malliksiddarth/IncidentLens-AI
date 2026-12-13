"""Integration tests against the running local stack (`make up`). Skipped automatically when it is down.

These inject real faults, so they take ~1-2 minutes and leave the environment reset afterwards."""

import asyncio
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from incidentlens.agents.mcp_client import MCPToolbox
from incidentlens.config import get_settings
from incidentlens.environment.faults import FaultInjector
from incidentlens.environment.traffic import TrafficGenerator
from incidentlens.telemetry.readers import DatabaseInspector, LogStore, PrometheusClient, to_iso

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def fi(live_stack):
    f = FaultInjector()
    f.reset_environment()
    yield f
    f.reset_environment()


def test_health_and_scrape_targets(live_stack):
    s = get_settings()
    body = httpx.get(f"{s.shop_api_url}/health", timeout=5).json()
    assert body["status"] == "ok" and body["checks"]["database"]["status"] == "up"
    jobs = {t["job"]: t["health"] for t in PrometheusClient().targets()}
    assert jobs.get("shop-api") == "up" and jobs.get("order-worker") == "up"


def test_traffic_produces_logs_and_metrics(live_stack):
    start = datetime.now(UTC)
    stats = TrafficGenerator(rps=6, seed=7).run(12)
    assert stats["requests"] > 30 and stats["by_status"].get("200", 0) > 10
    recs = LogStore().query(start, datetime.now(UTC), service="shop-api", min_level="INFO")
    assert len(recs) >= stats["requests"] * 0.8  # every request is logged (control-plane endpoints excluded)
    assert all("/internal" not in r.get("message", "") for r in recs)


def test_invalid_config_produces_genuine_error_telemetry(fi):
    start = datetime.now(UTC)
    fi.inject("invalid_config", seed=5)
    time.sleep(2.5)  # config hot-reload interval
    TrafficGenerator(rps=8, seed=8).run(15)
    end = datetime.now(UTC)
    errs = LogStore().query(start, end, service="shop-api", min_level="ERROR")
    assert any(str(r.get("exc_type", "")).endswith("ValueError") and "could not convert string to float" in r.get("exc_message", "") for r in errs)

    async def ask():
        async with MCPToolbox(to_iso(start - timedelta(seconds=5)), to_iso(end)) as tb:
            return await tb.call("get_deployment_history", {}), await tb.call("get_application_logs", {"min_level": "ERROR"})

    deps, logs = asyncio.run(ask())
    assert deps["ok"] and any("pricing.tax_rate" in (d.get("changed_keys") or []) for d in deps["data"]["deployments"])
    assert logs["ok"] and logs["data"]["total_matched"] > 0
    fi.reset_environment()
    body = httpx.get(f"{get_settings().shop_api_url}/health", timeout=5).json()
    assert body["status"] == "ok"


def test_pool_exhaustion_visible_in_postgres(fi):
    fi.inject("db_pool_exhaustion", seed=3)
    TrafficGenerator(rps=8, seed=9).run(12)
    st = DatabaseInspector().status()
    assert st["reachable"]
    idle_tx = [c for c in st["connections_by_application_and_state"] if c["application_name"] == "shop-api" and c["state"] == "idle in transaction"]
    assert idle_tx and idle_tx[0]["count"] >= 5
    out = fi.reset_environment()
    assert any("released" in a for a in out["actions"])
