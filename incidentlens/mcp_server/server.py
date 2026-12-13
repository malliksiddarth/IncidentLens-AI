"""IncidentLens observability MCP server (read-only).

Implements the Model Context Protocol with the official Python SDK's
``MCPServer`` and serves it over stdio. Run standalone with::

    python -m incidentlens.mcp_server

Tools (all read-only, annotated ``readOnlyHint=True``):
  get_application_logs, query_metrics, get_service_health, get_database_status,
  get_error_traces, get_deployment_history, search_incident_history
"""

from __future__ import annotations

import logging
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations

from incidentlens.storage.incidents import IncidentStore
from incidentlens.telemetry.readers import (
    METRIC_CATALOG,
    DatabaseInspector,
    DeploymentHistoryReader,
    LogStore,
    PrometheusClient,
    TraceStore,
    resolve_window,
    service_health,
)

for _noisy in ("httpx", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)

mcp = MCPServer(
    name="incidentlens-observability",
    version="0.1.0",
    log_level="WARNING",
    instructions=(
        "Read-only observability tools for the shop platform (shop-api, order-worker, PostgreSQL, payment gateway). "
        "Time parameters are ISO-8601 UTC timestamps; when omitted, tools look back `minutes` from now. "
        "Relative times like 'T-95s' are seconds before the window end."
    ),
)


def _clamp(v: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, int(v)))


@mcp.tool(annotations=READ_ONLY)
def get_application_logs(
    service: str | None = None,
    min_level: str = "WARNING",
    search: str | None = None,
    start_time: str | None = None,
    end_time: str | None = None,
    minutes: int = 15,
    limit: int = 10,
) -> dict[str, Any]:
    """Retrieve application logs grouped into message patterns.

    Args:
        service: 'shop-api' or 'order-worker' (default: all services).
        min_level: minimum severity: DEBUG, INFO, WARNING, ERROR or CRITICAL.
        search: case-insensitive substring to match in message or exception text.
        start_time: window start (ISO-8601 UTC). end_time: window end.
        minutes: look-back when start_time is not given.
        limit: number of most recent raw entries to include (max 30).
    """
    start, end = resolve_window(start_time, end_time, minutes)
    return LogStore().summarize(start, end, service, min_level, search, limit=_clamp(limit, 1, 30))


@mcp.tool(annotations=READ_ONLY)
def query_metrics(
    metric: str = "overview",
    start_time: str | None = None,
    end_time: str | None = None,
    minutes: int = 15,
    step: str = "10s",
) -> dict[str, Any]:
    """Query Prometheus metrics with baseline-vs-recent summaries and first-anomaly timestamps.

    Args:
        metric: 'overview' for the golden signals, a catalog name (see `available_metrics`
            in the response), or a raw PromQL expression.
        start_time / end_time: ISO-8601 UTC window; minutes: look-back when start_time is absent.
        step: range-query resolution such as '10s'.
    """
    start, end = resolve_window(start_time, end_time, minutes)
    prom = PrometheusClient()
    if metric == "overview":
        out = prom.overview(start, end, step)
    else:
        out = prom.metric_summary(metric, start, end, step)
    out["available_metrics"] = sorted(METRIC_CATALOG)
    return out


@mcp.tool(annotations=READ_ONLY)
def get_service_health() -> dict[str, Any]:
    """Current health: shop-api /health response, Prometheus scrape targets, worker heartbeat age, firing alerts."""
    return service_health()


@mcp.tool(annotations=READ_ONLY)
def get_database_status() -> dict[str, Any]:
    """Current PostgreSQL status from a read-only monitoring connection: reachability, uptime,
    connections by application/state, long-running transactions and lock waits."""
    return DatabaseInspector().status()


@mcp.tool(annotations=READ_ONLY)
def get_error_traces(
    service: str | None = None,
    start_time: str | None = None,
    end_time: str | None = None,
    minutes: int = 15,
    limit: int = 8,
    include_slow: bool = True,
) -> dict[str, Any]:
    """Summarise OpenTelemetry traces: error spans grouped by exception, latency per operation and
    the slowest traces with a child-span time breakdown."""
    start, end = resolve_window(start_time, end_time, minutes)
    return TraceStore().error_traces(start, end, service, limit=_clamp(limit, 1, 20), include_slow=include_slow)


@mcp.tool(annotations=READ_ONLY)
def get_deployment_history(
    start_time: str | None = None,
    end_time: str | None = None,
    minutes: int = 120,
    limit: int = 20,
) -> dict[str, Any]:
    """Deployments, configuration changes and rollbacks recorded by the delivery pipeline."""
    start, end = resolve_window(start_time, end_time, minutes)
    return DeploymentHistoryReader().recent(start, end, limit=_clamp(limit, 1, 50))


@mcp.tool(annotations=READ_ONLY)
def search_incident_history(query: str, limit: int = 5) -> dict[str, Any]:
    """Keyword search over previously completed investigations (root cause, summary, remediation, outcome)."""
    results = IncidentStore().search(query, limit=_clamp(limit, 1, 10))
    return {"query": query, "results": results, "count": len(results)}


def main() -> None:
    mcp.run("stdio")


if __name__ == "__main__":
    main()
