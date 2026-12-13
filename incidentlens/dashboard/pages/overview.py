"""Overview: live health of the shop platform, straight from Prometheus, PostgreSQL and the services."""

from __future__ import annotations

from datetime import timedelta

import plotly.express as px
import streamlit as st

from incidentlens.dashboard.common import PLOT_LAYOUT, dot, fmt_ts, job_manager, page_setup, prom_frame, utcnow
from incidentlens.telemetry.readers import METRIC_CATALOG, DatabaseInspector, PrometheusClient, service_health

page_setup("Platform overview", "Real-time health of the sample e-commerce platform (shop-api, order-worker, PostgreSQL, payment gateway).", "live")

c1, c2 = st.columns([3, 1])
with c2:
    minutes = st.select_slider("Chart window", options=[5, 10, 15, 30, 60], value=15, format_func=lambda m: f"{m} min")
    auto = st.toggle("Auto-refresh (5 s)", value=True)


@st.fragment(run_every=5 if auto else None)
def live_panel():
    prom = PrometheusClient(timeout=4)
    now = utcnow()
    try:
        health = service_health()
    except Exception as exc:  # pragma: no cover - UI path
        health = {"error": str(exc)}

    def instant(promql: str):
        try:
            res = prom.query(promql)
            return float(res[0]["value"][1]) if res else None
        except Exception:
            return None

    rps = instant(METRIC_CATALOG["request_rate"]["promql"])
    err = instant(METRIC_CATALOG["error_rate"]["promql"])
    p95 = instant(METRIC_CATALOG["latency_p95"]["promql"])
    pool = instant("shop_db_pool_checked_out")
    pending = instant("shop_orders_pending")
    db_up = instant("shop_db_up")

    # ---------------------------------------------------------------- status row ----
    shop = health.get("shop_api", {})
    shop_ok = shop.get("http_status") == 200 and shop.get("body", {}).get("status") == "ok"
    targets = health.get("scrape_targets") if isinstance(health.get("scrape_targets"), list) else []
    worker_t = next((t for t in targets if t["job"] == "order-worker"), None)
    hb = health.get("order_worker_last_heartbeat_age_s")
    worker_ok = bool(worker_t and worker_t["health"] == "up" and isinstance(hb, (int, float)) and hb < 30)
    alerts = health.get("active_alerts") if isinstance(health.get("active_alerts"), list) else []
    firing = [a for a in alerts if a["state"] == "firing"]
    inv = job_manager().active("investigation")

    cols = st.columns(5)
    cards = [
        ("shop-api", "ok" if shop_ok else ("warn" if shop.get("http_status") else "bad"),
         f"HTTP {shop.get('http_status', 'unreachable')} · {shop.get('body', {}).get('status', '?')} · "
         f"db {shop.get('body', {}).get('checks', {}).get('database', {}).get('status', '?')} · "
         f"gateway {shop.get('body', {}).get('checks', {}).get('payment_gateway', {}).get('status', '?')}"),
        ("order-worker", "ok" if worker_ok else "bad", f"scrape={worker_t['health'] if worker_t else '?'} · heartbeat {hb if hb is not None else '?'}s ago"),
        ("PostgreSQL", "ok" if db_up == 1 else ("bad" if db_up == 0 else "idle"), "health check up" if db_up == 1 else "health check failing" if db_up == 0 else "no data"),
        ("Active alerts", "bad" if firing else ("warn" if alerts else "ok"), f"{len(firing)} firing · {len(alerts) - len(firing)} pending"),
        ("AI investigation", "warn" if inv else "idle", f"running: {inv.label}" if inv else "none running"),
    ]
    for col, (name, state, detail) in zip(cols, cards):
        col.markdown(f'<div class="il-card"><h4>{dot(state)}{name}</h4><div class="il-kv">{detail}</div></div>', unsafe_allow_html=True)

    k = st.columns(6)
    k[0].metric("Requests / s", f"{rps:.2f}" if rps is not None else "-")
    k[1].metric("5xx error rate", f"{100 * err:.1f}%" if err is not None else "-")
    k[2].metric("p95 latency", f"{1000 * p95:.0f} ms" if p95 is not None and p95 == p95 else "-")
    k[3].metric("DB pool in use", f"{pool:.0f} / 10" if pool is not None else "-")
    k[4].metric("Orders pending", f"{pending:.0f}" if pending is not None else "-")
    k[5].metric("Firing alerts", len(firing))

    if firing or alerts:
        st.markdown("**Active incidents (Prometheus alerts)**")
        st.dataframe(
            [{"alert": a["alert"], "state": a["state"], "severity": a["severity"], "service": a["service"], "since": fmt_ts(a["active_at"]), "summary": a["summary"]} for a in alerts],
            hide_index=True, width="stretch",
        )

    # ---------------------------------------------------------------- charts ----
    start = now - timedelta(minutes=minutes)
    step = "5s" if minutes <= 15 else "15s"

    def chart(col, title, promql, label=None, scale=1.0, unit=""):
        try:
            df = prom_frame(prom.query_range(promql, start, now, step), label, scale)
        except Exception as exc:
            col.warning(f"{title}: {exc}")
            return
        if df.empty:
            col.info(f"{title}: no data in window")
            return
        fig = px.line(df, x="time", y="value", color="series", title=title)
        fig.update_layout(**PLOT_LAYOUT, height=260, yaxis_title=unit, xaxis_title=None, showlegend=df["series"].nunique() > 1)
        col.plotly_chart(fig, width="stretch", config={"displayModeBar": False})

    r1 = st.columns(2)
    chart(r1[0], "Request volume by status", 'sum by (status) (rate(shop_http_requests_total[1m]))', "status", unit="req/s")
    chart(r1[1], "5xx error rate", METRIC_CATALOG["error_rate"]["promql"], scale=100, unit="%")
    r2 = st.columns(2)
    chart(r2[0], "p95 latency by route", METRIC_CATALOG["latency_p95_by_route"]["promql"], "route", scale=1000, unit="ms")
    chart(r2[1], "Payment gateway p95", METRIC_CATALOG["payment_gateway_latency_p95"]["promql"], scale=1000, unit="ms")
    r3 = st.columns(2)
    chart(r3[0], "DB connection pool checked out", "shop_db_pool_checked_out", unit="connections")
    chart(r3[1], "Order queue: pending orders", "shop_orders_pending", unit="orders")

    # ---------------------------------------------------------------- database ----
    with st.expander("PostgreSQL status (pg_stat_activity)", expanded=False):
        db = DatabaseInspector().status()
        if not db.get("reachable"):
            st.error(f"PostgreSQL unreachable: {db.get('error')}")
        else:
            a, b, c = st.columns(3)
            a.metric("Server version", db.get("server_version", "?").split(" ")[0])
            b.metric("max_connections", db.get("max_connections"))
            c.metric("Long-running transactions", len(db.get("long_running_transactions", [])))
            st.dataframe(db.get("connections_by_application_and_state", []), hide_index=True, width="stretch")
    st.caption(f"Last refresh {now.strftime('%H:%M:%S')} UTC · sources: Prometheus {prom.base}, /health, pg_stat_activity")


with c1:
    st.caption("Values are queried from Prometheus, the services' /health endpoints and pg_stat_activity on every refresh.")
live_panel()
