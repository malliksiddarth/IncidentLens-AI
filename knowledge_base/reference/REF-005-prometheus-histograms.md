---
id: REF-005
title: Technical notes — Prometheus histograms, rates and staleness
doc_type: reference
components: [observability]
failure_modes: []
last_reviewed: 2026-11-12
references:
  - https://prometheus.io/docs/practices/histograms/
  - https://prometheus.io/docs/prometheus/latest/querying/functions/#histogram_quantile
  - https://prometheus.io/docs/prometheus/latest/querying/basics/#staleness
---

# Technical notes — Prometheus histograms, rates and staleness

Original summary notes; see the official Prometheus documentation for details.

- `histogram_quantile(0.95, sum by (le) (rate(x_bucket[1m])))` estimates the p95
  from bucket counts; the estimate is bounded by bucket edges (shop-api buckets:
  0.01 … 13 s), so values are approximate.
- `rate(counter[1m])` needs at least two samples in the window; right after a
  process starts, or after it stops being scraped, rates are missing.
- When a target cannot be scraped, Prometheus records `up{job=…} = 0` and the
  target's series become *stale* (no data) after ~5 minutes or immediately on a
  failed scrape. "No data" for `worker_throughput` together with `worker_up = 0`
  means the worker is not running — not that it processed zero orders.
- Gauges reported by one process about another component (e.g. shop-api reporting
  `shop_orders_pending`) keep their last value when the reporter cannot refresh
  them.
