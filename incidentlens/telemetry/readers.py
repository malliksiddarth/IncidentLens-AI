"""Read-only access to the telemetry the sample application produced.

These readers back the MCP tools (and the dashboard's Live Logs page). They
summarise raw telemetry into compact, LLM-friendly structures: message
templates with counts, error-span groups, metric summaries with baseline vs.
recent values. Nothing here is scenario-specific, and nothing may read the
fault-injection ground truth (see ``_assert_safe``).
"""

from __future__ import annotations

import json
import math
import re
import statistics
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import psycopg2

from incidentlens.config import get_settings

LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}


# ------------------------------------------------------------------ time ----
def to_iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_time(value: str | float | datetime | None) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=UTC)
    s = str(value).strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(s)
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def resolve_window(start_time: Any = None, end_time: Any = None, minutes: float | None = 15) -> tuple[datetime, datetime]:
    end = parse_time(end_time) or datetime.now(UTC)
    start = parse_time(start_time) or (end - timedelta(minutes=minutes or 15))
    return start, end


def rel(ts_iso: str | None, end: datetime) -> str | None:
    """Human-friendly offset relative to the window end, e.g. 'T-95s'."""
    if not ts_iso:
        return None
    try:
        delta = (end - parse_time(ts_iso)).total_seconds()
    except ValueError:
        return None
    return f"T-{int(delta)}s" if delta >= 0 else f"T+{int(-delta)}s"


def _assert_safe(path: Path) -> None:
    gt = get_settings().ground_truth_dir.resolve()
    if gt == path.resolve() or gt in path.resolve().parents:
        raise PermissionError("access to fault-injection ground truth is not permitted")


def _jsonl_files(directory: Path, stem: str) -> list[Path]:
    files = [directory / f"{stem}.jsonl"] + [directory / f"{stem}.jsonl.{i}" for i in range(1, 6)]
    return [f for f in files if f.exists()]


def _read_jsonl_window(files: list[Path], start_iso: str, end_iso: str, ts_key: str) -> list[dict]:
    out: list[dict] = []
    prefix = f'{{"{ts_key}": "'
    for f in files:
        _assert_safe(f)
        with open(f, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if line.startswith(prefix):
                    ts = line[len(prefix): len(prefix) + 24]
                    if ts < start_iso or ts > end_iso:
                        continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                ts = rec.get(ts_key, "")
                if start_iso <= ts <= end_iso:
                    out.append(rec)
    out.sort(key=lambda r: r.get(ts_key, ""))
    return out


# ------------------------------------------------------------------ logs ----
_TEMPLATE_RULES = [
    (re.compile(r"\b[0-9a-f]{12,}\b"), "<hex>"),
    (re.compile(r"\b\d+(\.\d+)?\b"), "<n>"),
    (re.compile(r"'[^']{0,80}'"), "'<s>'"),
]


_BOILERPLATE = re.compile(r"\s*\(Background on this error at: [^)]*\)")
_SPACES = re.compile(r"(?:\\n|\\t|\s)+")


def clean_text(text: str | None, limit: int = 240) -> str:
    """Drop library boilerplate (SQLAlchemy doc links) and collapse whitespace so LLMs see compact, unique text."""
    if not text:
        return ""
    t = _SPACES.sub(" ", _BOILERPLATE.sub("", text)).strip()
    return t[:limit]


def message_template(msg: str) -> str:
    t = msg[:200]
    for rx, repl in _TEMPLATE_RULES:
        t = rx.sub(repl, t)
    return t


class LogStore:
    def __init__(self, log_dir: Path | None = None) -> None:
        self.dir = log_dir or get_settings().log_dir

    def services(self) -> list[str]:
        return sorted({p.name.split(".jsonl")[0] for p in self.dir.glob("*.jsonl*")})

    def query(
        self,
        start: datetime,
        end: datetime,
        service: str | None = None,
        min_level: str = "INFO",
        search: str | None = None,
    ) -> list[dict]:
        services = [service] if service else self.services()
        recs: list[dict] = []
        for svc in services:
            recs.extend(_read_jsonl_window(_jsonl_files(self.dir, svc), to_iso(start), to_iso(end), "ts"))
        floor = LEVELS.get(min_level.upper(), 20)
        needle = search.lower() if search else None
        out = []
        for r in recs:
            if LEVELS.get(r.get("level", "INFO"), 20) < floor:
                continue
            if needle and needle not in (r.get("message", "") + " " + r.get("exc_message", "") + " " + r.get("exc_type", "")).lower():
                continue
            out.append(r)
        out.sort(key=lambda r: r["ts"])
        return out

    def last_seen_by_service(self, start: datetime, end: datetime) -> dict[str, str]:
        res = {}
        for svc in self.services():
            recs = _read_jsonl_window(_jsonl_files(self.dir, svc), to_iso(start), to_iso(end), "ts")
            if recs:
                res[svc] = recs[-1]["ts"]
        return res

    def summarize(
        self,
        start: datetime,
        end: datetime,
        service: str | None = None,
        min_level: str = "WARNING",
        search: str | None = None,
        limit: int = 10,
        max_patterns: int = 8,
    ) -> dict:
        entries = self.query(start, end, service, min_level, search)
        groups: dict[tuple, dict] = {}
        for e in entries:
            key = (e.get("service"), e.get("level"), message_template(e.get("message", "")), e.get("exc_type"))
            g = groups.get(key)
            if g is None:
                g = groups[key] = {
                    "service": key[0],
                    "level": key[1],
                    "pattern": key[2],
                    "exception_type": key[3],
                    "count": 0,
                    "first_seen": e["ts"],
                    "example_message": clean_text(e.get("message"), 220),
                    "example_exception": clean_text(e.get("exc_message"), 240) or None,
                }
            g["count"] += 1
            g["last_seen"] = e["ts"]
        patterns = sorted(groups.values(), key=lambda g: (-LEVELS.get(g["level"], 20), -g["count"]))[:max_patterns]
        for p in patterns:
            p["first_seen_rel"] = rel(p["first_seen"], end)
            p["last_seen_rel"] = rel(p.get("last_seen"), end)
        last_seen = self.last_seen_by_service(start, end)
        return {
            "window": {"start": to_iso(start), "end": to_iso(end)},
            "filters": {"service": service, "min_level": min_level, "search": search},
            "total_matched": len(entries),
            "by_level": dict(Counter(e.get("level") for e in entries)),
            "by_service": dict(Counter(e.get("service") for e in entries)),
            "last_log_seen_by_service": {k: {"ts": v, "rel": rel(v, end)} for k, v in last_seen.items()},
            "patterns": patterns,
            "recent_entries": [
                {
                    "ts": e["ts"],
                    "level": e.get("level"),
                    "service": e.get("service"),
                    "message": clean_text(e.get("message"), 200),
                    **({"exception": f"{e.get('exc_type')}: {clean_text(e.get('exc_message'), 160)}"} if e.get("exc_type") else {}),
                }
                for e in entries[-limit:]
            ],
        }


# ---------------------------------------------------------------- traces ----
def _pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    v = sorted(values)
    return v[min(len(v) - 1, int(round(q * (len(v) - 1))))]


class TraceStore:
    def __init__(self, trace_dir: Path | None = None) -> None:
        self.dir = trace_dir or get_settings().trace_dir

    def spans(self, start: datetime, end: datetime, service: str | None) -> list[dict]:
        stems = [service] if service else sorted({p.name.split(".jsonl")[0] for p in self.dir.glob("*.jsonl*")})
        s_iso, e_iso = to_iso(start), to_iso(end)
        out = []
        for st in stems:
            for f in _jsonl_files(self.dir, st):
                _assert_safe(f)
                with open(f, encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        i = line.find('"start": "')
                        if i >= 0:
                            ts = line[i + 10: i + 34]
                            if ts < s_iso or ts > e_iso:
                                continue
                        try:
                            out.append(json.loads(line))
                        except json.JSONDecodeError:
                            continue
        return out

    def error_traces(self, start: datetime, end: datetime, service: str | None = None, limit: int = 8, include_slow: bool = True) -> dict:
        spans = self.spans(start, end, service)
        by_trace: dict[str, list[dict]] = defaultdict(list)
        for sp in spans:
            by_trace[sp["trace_id"]].append(sp)

        groups: dict[tuple, dict] = {}
        for sp in spans:
            if sp.get("status") != "ERROR" and not sp.get("events"):
                continue
            ev = (sp.get("events") or [{}])[0]
            etype = ev.get("type") or (sp.get("status_description") or "").split(":")[0] or "error"
            key = (sp["service"], sp["name"], etype)
            g = groups.get(key)
            if g is None:
                g = groups[key] = {
                    "service": sp["service"],
                    "span_name": sp["name"],
                    "exception_type": etype,
                    "example_message": clean_text(ev.get("message") or sp.get("status_description"), 240),
                    "count": 0,
                    "first_seen": sp["start"],
                    "example_trace_id": sp["trace_id"],
                }
            g["count"] += 1
            g["last_seen"] = sp["start"]
        error_groups = sorted(groups.values(), key=lambda g: -g["count"])[:limit]
        for g in error_groups:
            g["first_seen_rel"] = rel(g["first_seen"], end)

        # latency by operation for server spans + key internal/client spans
        ops: dict[str, list[float]] = defaultdict(list)
        for sp in spans:
            if sp.get("kind") in ("SERVER", "INTERNAL") or sp["name"].startswith("payment."):
                ops[f"{sp['service']}::{sp['name']}"].append(sp["duration_ms"])
        latency = sorted(
            (
                {
                    "operation": k,
                    "count": len(v),
                    "p50_ms": round(_pct(v, 0.5), 1),
                    "p95_ms": round(_pct(v, 0.95), 1),
                    "max_ms": round(max(v), 1),
                }
                for k, v in ops.items()
                if len(v) >= 3
            ),
            key=lambda d: -d["p95_ms"],
        )[:8]

        slowest = []
        if include_slow:
            roots = [sp for sp in spans if sp.get("parent_span_id") is None and sp.get("kind") == "SERVER"]
            for root in sorted(roots, key=lambda s: -s["duration_ms"])[:3]:
                children = defaultdict(float)
                for sp in by_trace[root["trace_id"]]:
                    if sp["span_id"] != root["span_id"]:
                        children[sp["name"]] += sp["duration_ms"]
                breakdown = sorted(children.items(), key=lambda kv: -kv[1])[:4]
                slowest.append(
                    {
                        "trace_id": root["trace_id"],
                        "root_span": root["name"],
                        "duration_ms": root["duration_ms"],
                        "status": root["status"],
                        "at": root["start"],
                        "child_breakdown_ms": [
                            {"span": n, "ms": round(ms, 1), "share": round(ms / root["duration_ms"], 2) if root["duration_ms"] else 0}
                            for n, ms in breakdown
                        ],
                    }
                )
        return {
            "window": {"start": to_iso(start), "end": to_iso(end)},
            "spans_scanned": len(spans),
            "error_spans_total": sum(g["count"] for g in groups.values()),
            "error_groups": error_groups,
            "latency_by_operation": latency,
            "slowest_traces": slowest,
        }


# --------------------------------------------------------------- metrics ----
# min_change: the smallest deviation from the window's baseline that matters, in the metric's unit.
# worse: the direction that indicates a problem ("both" = any shift). Used for the "first anomalous" timestamp.
METRIC_CATALOG: dict[str, dict] = {
    "request_rate": {"promql": "sum(rate(shop_http_requests_total[1m]))", "unit": "req/s", "min_change": 1.0, "worse": "both"},
    "error_rate": {
        "promql": 'sum(rate(shop_http_requests_total{status=~"5.."}[1m])) / clamp_min(sum(rate(shop_http_requests_total[1m])), 0.001)',
        "unit": "ratio", "min_change": 0.02, "worse": "up",
    },
    "errors_by_route": {"promql": 'sum by (route, status) (rate(shop_http_requests_total{status=~"5.."}[1m]))', "unit": "req/s", "min_change": 0.02, "worse": "up"},
    "latency_p95": {
        "promql": "histogram_quantile(0.95, sum by (le) (rate(shop_http_request_duration_seconds_bucket[1m])))",
        "unit": "s", "min_change": 0.25, "worse": "up",
    },
    "latency_p95_by_route": {
        "promql": "histogram_quantile(0.95, sum by (le, route) (rate(shop_http_request_duration_seconds_bucket[1m])))",
        "unit": "s", "min_change": 0.25, "worse": "up",
    },
    "payment_gateway_latency_p95": {
        "promql": "histogram_quantile(0.95, sum by (le) (rate(shop_payment_gateway_duration_seconds_bucket[1m])))",
        "unit": "s", "min_change": 0.25, "worse": "up",
    },
    "payment_gateway_errors": {"promql": "sum by (type) (rate(shop_payment_gateway_errors_total[1m]))", "unit": "err/s", "min_change": 0.02, "worse": "up"},
    "db_health_check_up": {"promql": "shop_db_up", "unit": "bool", "min_change": 0.5, "worse": "down"},
    "db_pool_checked_out": {"promql": "shop_db_pool_checked_out", "unit": "connections", "min_change": 3, "worse": "up"},
    "db_pool_utilization": {
        "promql": "shop_db_pool_checked_out / (shop_db_pool_size + shop_db_pool_max_overflow)",
        "unit": "ratio", "min_change": 0.3, "worse": "up",
    },
    "orders_pending": {"promql": "shop_orders_pending", "unit": "orders", "min_change": 5, "worse": "up"},
    "oldest_pending_order_age": {"promql": "shop_oldest_pending_order_age_seconds", "unit": "s", "min_change": 10, "worse": "up"},
    "worker_up": {"promql": 'up{job="order-worker"}', "unit": "bool", "min_change": 0.5, "worse": "down"},
    "api_up": {"promql": 'up{job="shop-api"}', "unit": "bool", "min_change": 0.5, "worse": "down"},
    "worker_throughput": {"promql": "sum(rate(worker_orders_processed_total[1m]))", "unit": "orders/s", "min_change": 0.2, "worse": "down"},
    "worker_poll_errors": {"promql": "sum(rate(worker_poll_errors_total[1m]))", "unit": "err/s", "min_change": 0.02, "worse": "up"},
    "order_failures_by_reason": {"promql": "sum by (reason) (rate(shop_order_failures_total[1m]))", "unit": "orders/s", "min_change": 0.02, "worse": "up"},
    "requests_in_flight": {"promql": "shop_http_requests_in_flight", "unit": "requests", "min_change": 3, "worse": "up"},
}

OVERVIEW_METRICS = [
    "request_rate",
    "error_rate",
    "latency_p95",
    "payment_gateway_latency_p95",
    "db_health_check_up",
    "db_pool_utilization",
    "orders_pending",
    "oldest_pending_order_age",
    "worker_up",
    "worker_throughput",
]


def _num(v: str) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else f


def summarize_series(
    points: list[tuple[float, float]],
    end: datetime,
    baseline_fraction: float = 0.4,
    min_change: float = 0.05,
    worse: str = "both",
) -> dict:
    """Baseline vs. recent statistics and the first anomalous timestamp.

    A point is anomalous when it moves away from the baseline mean, in the ``worse`` direction, by more than
    max(3 standard deviations, 25% of the baseline, ``min_change``)."""
    if not points:
        return {"datapoints": 0}
    vals = [v for _, v in points]
    n_base = max(1, int(len(points) * baseline_fraction))
    base = vals[:n_base]
    recent = vals[-max(1, len(vals) // 4):]
    b_mean = statistics.fmean(base)
    b_std = statistics.pstdev(base) if len(base) > 1 else 0.0
    thr = max(3 * b_std, 0.25 * abs(b_mean), min_change)
    sign = {"up": 1.0, "down": -1.0}.get(worse)
    first_anom = None
    for ts, v in points[n_base:]:
        delta = v - b_mean
        if (sign * delta if sign else abs(delta)) > thr:
            first_anom = to_iso(datetime.fromtimestamp(ts, tz=UTC))
            break
    last_ts = to_iso(datetime.fromtimestamp(points[-1][0], tz=UTC))
    return {
        "datapoints": len(points),
        "baseline_avg": round(b_mean, 4),
        "recent_avg": round(statistics.fmean(recent), 4),
        "min": round(min(vals), 4),
        "max": round(max(vals), 4),
        "last": round(vals[-1], 4),
        "last_sample_at": last_ts,
        "last_sample_rel": rel(last_ts, end),
        "first_anomalous_at": first_anom,
        "first_anomalous_rel": rel(first_anom, end) if first_anom else None,
    }


class PrometheusClient:
    def __init__(self, base_url: str | None = None, timeout: float = 8.0) -> None:
        self.base = (base_url or get_settings().prometheus_url).rstrip("/")
        self.timeout = timeout

    def _get(self, path: str, params: dict) -> Any:
        r = httpx.get(f"{self.base}{path}", params=params, timeout=self.timeout)
        r.raise_for_status()
        body = r.json()
        if body.get("status") != "success":
            raise RuntimeError(body.get("error", "prometheus query failed"))
        return body["data"]

    def query(self, promql: str, at: datetime | None = None) -> list[dict]:
        params = {"query": promql}
        if at:
            params["time"] = at.timestamp()
        return self._get("/api/v1/query", params)["result"]

    def query_range(self, promql: str, start: datetime, end: datetime, step: str = "10s") -> list[dict]:
        data = self._get("/api/v1/query_range", {"query": promql, "start": start.timestamp(), "end": end.timestamp(), "step": step})
        return data["result"]

    def targets(self) -> list[dict]:
        data = self._get("/api/v1/targets", {})
        return [
            {
                "job": t["labels"].get("job"),
                "health": t.get("health"),
                "last_scrape": t.get("lastScrape"),
                "last_error": t.get("lastError") or None,
            }
            for t in data.get("activeTargets", [])
        ]

    def alerts(self) -> list[dict]:
        data = self._get("/api/v1/alerts", {})
        return [
            {
                "alert": a["labels"].get("alertname"),
                "state": a.get("state"),
                "severity": a["labels"].get("severity"),
                "service": a["labels"].get("service"),
                "active_at": a.get("activeAt"),
                "summary": a.get("annotations", {}).get("summary"),
            }
            for a in data.get("alerts", [])
        ]

    def metric_summary(self, metric: str, start: datetime, end: datetime, step: str = "10s", max_points: int = 16) -> dict:
        spec = METRIC_CATALOG.get(metric, {})
        promql, unit = spec.get("promql", metric), spec.get("unit")
        sens = {"min_change": spec.get("min_change", 0.05), "worse": spec.get("worse", "both")}
        result = self.query_range(promql, start, end, step)
        series = []
        for s in result[:8]:
            pts = [(float(ts), _num(v)) for ts, v in s.get("values", [])]
            pts = [(t, v) for t, v in pts if v is not None]
            stride = max(1, len(pts) // max_points)
            series.append(
                {
                    "labels": {k: v for k, v in s.get("metric", {}).items() if k not in ("__name__", "instance")},
                    "summary": summarize_series(pts, end, **sens),
                    "points": [
                        [datetime.fromtimestamp(t, tz=UTC).strftime("%H:%M:%S"), round(v, 4)] for t, v in pts[::stride]
                    ],
                }
            )
        return {
            "metric": metric,
            "promql": promql,
            "unit": unit,
            "window": {"start": to_iso(start), "end": to_iso(end)},
            "series": series,
            "note": None if series else "no data returned for this window (target down or metric not emitted)",
        }

    def overview(self, start: datetime, end: datetime, step: str = "10s") -> dict:
        out = {}
        for m in OVERVIEW_METRICS:
            try:
                res = self.metric_summary(m, start, end, step, max_points=1)
                if res["series"]:
                    s = res["series"][0]["summary"]
                    out[m] = {
                        "unit": res["unit"],
                        **{k: s.get(k) for k in ("baseline_avg", "recent_avg", "max", "last", "last_sample_rel", "first_anomalous_rel")},
                    }
                else:
                    out[m] = {"unit": res["unit"], "note": "no data in window"}
            except Exception as exc:  # keep partial results
                out[m] = {"error": f"{type(exc).__name__}: {exc}"[:200]}
        return {"window": {"start": to_iso(start), "end": to_iso(end)}, "metrics": out}


# --------------------------------------------------------------- database ----
class DatabaseInspector:
    def __init__(self, dsn: str | None = None) -> None:
        self.dsn = dsn or get_settings().monitor_dsn

    def status(self) -> dict:
        t0 = time.perf_counter()
        try:
            conn = psycopg2.connect(self.dsn)
        except psycopg2.Error as exc:
            return {
                "reachable": False,
                "error_type": type(exc).__name__,
                "error": str(exc).strip()[:400],
                "connect_ms": round((time.perf_counter() - t0) * 1000, 1),
            }
        try:
            conn.set_session(readonly=True, autocommit=True)
            with conn.cursor() as cur:
                cur.execute("SHOW server_version")
                version = cur.fetchone()[0]
                cur.execute("SELECT EXTRACT(EPOCH FROM now() - pg_postmaster_start_time()), current_setting('max_connections')::int")
                uptime, max_conn = cur.fetchone()
                cur.execute(
                    """SELECT COALESCE(NULLIF(application_name,''),'(none)'), COALESCE(state,'(background)'), count(*),
                              COALESCE(MAX(EXTRACT(EPOCH FROM now() - xact_start)),0),
                              COALESCE(MAX(EXTRACT(EPOCH FROM now() - state_change)),0)
                       FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid()
                       GROUP BY 1,2 ORDER BY 3 DESC"""
                )
                by_app = [
                    {
                        "application_name": a,
                        "state": s,
                        "count": c,
                        "oldest_transaction_age_s": round(float(x), 1),
                        "oldest_in_state_s": round(float(sc), 1),
                    }
                    for a, s, c, x, sc in cur.fetchall()
                ]
                cur.execute(
                    """SELECT pid, application_name, state, EXTRACT(EPOCH FROM now() - xact_start), left(query, 120)
                       FROM pg_stat_activity
                       WHERE datname = current_database() AND xact_start IS NOT NULL
                         AND now() - xact_start > interval '20 seconds' AND pid <> pg_backend_pid()
                       ORDER BY xact_start LIMIT 10"""
                )
                long_tx = [
                    {"pid": p, "application_name": a, "state": s, "transaction_age_s": round(float(age), 1), "query": q}
                    for p, a, s, age, q in cur.fetchall()
                ]
                cur.execute("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'")
                waiting = cur.fetchone()[0]
                cur.execute("SELECT pg_database_size(current_database()) / 1048576.0")
                size_mb = float(cur.fetchone()[0])
            total = sum(x["count"] for x in by_app)
            return {
                "reachable": True,
                "connect_ms": round((time.perf_counter() - t0) * 1000, 1),
                "server_version": version,
                "uptime_seconds": round(float(uptime)),
                "max_connections": max_conn,
                "connections_total": total,
                "connections_by_application_and_state": by_app,
                "long_running_transactions": long_tx,
                "sessions_waiting_on_locks": waiting,
                "database_size_mb": round(size_mb, 1),
            }
        finally:
            conn.close()


# ------------------------------------------------------------ deployments ----
class DeploymentHistoryReader:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or get_settings().deployments_path

    def recent(self, start: datetime, end: datetime, limit: int = 20) -> dict:
        _assert_safe(self.path)
        recs = []
        if self.path.exists():
            for line in self.path.read_text().splitlines():
                if not line.strip():
                    continue
                r = json.loads(line)
                ts = parse_time(r["timestamp"])
                if start <= ts <= end:
                    r["rel"] = rel(r["timestamp"], end)
                    recs.append(r)
        recs = recs[-limit:]
        recs.reverse()
        return {"window": {"start": to_iso(start), "end": to_iso(end)}, "count": len(recs), "deployments": recs}


# ---------------------------------------------------------------- health ----
def service_health(end: datetime | None = None) -> dict:
    s = get_settings()
    end = end or datetime.now(UTC)
    out: dict[str, Any] = {"checked_at": to_iso(datetime.now(UTC))}
    try:
        r = httpx.get(f"{s.shop_api_url}/health", timeout=6.0)
        out["shop_api"] = {"http_status": r.status_code, "body": r.json()}
    except Exception as exc:
        out["shop_api"] = {"reachable": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
    prom = PrometheusClient()
    try:
        out["scrape_targets"] = prom.targets()
    except Exception as exc:
        out["scrape_targets"] = {"error": f"{type(exc).__name__}: {exc}"[:200]}
    try:
        res = prom.query("max_over_time(worker_last_heartbeat_timestamp_seconds[30m])")
        if res:
            hb = float(res[0]["value"][1])
            out["order_worker_last_heartbeat_age_s"] = round(time.time() - hb, 1)
        else:
            out["order_worker_last_heartbeat_age_s"] = None
    except Exception as exc:
        out["order_worker_last_heartbeat_age_s"] = f"error: {exc}"[:120]
    try:
        out["active_alerts"] = prom.alerts()
    except Exception as exc:
        out["active_alerts"] = {"error": f"{type(exc).__name__}: {exc}"[:200]}
    return out
