---
id: REF-002
title: Observability signal guide and normal baselines
doc_type: reference
components: [shop-api, order-worker, database, payment-gateway]
failure_modes: [no_incident]
last_reviewed: 2026-11-25
references:
  - https://sre.google/sre-book/monitoring-distributed-systems/#xref_monitoring_golden-signals
  - https://prometheus.io/docs/prometheus/latest/querying/basics/
---

# Observability signal guide and normal baselines

## Metric catalogue (names accepted by `query_metrics`)
| Name | Meaning | Normal range |
|---|---|---|
| request_rate | requests/s to shop-api | depends on traffic (2–10 in tests) |
| error_rate | share of 5xx responses | < 0.01 |
| latency_p95 | p95 request latency (s) | 0.05–0.15 s |
| latency_p95_by_route | p95 per route | `/orders` slightly higher than `/products` |
| payment_gateway_latency_p95 | p95 of PayFlow authorization (s) | 0.05–0.12 s |
| db_health_check_up | shop-api DB health check succeeded (1/0) | 1 |
| db_pool_checked_out / db_pool_utilization | connections in use / share of 10 | 0–3 / < 0.3 |
| orders_pending | orders waiting for the worker | < 10 |
| oldest_pending_order_age | age of oldest pending order (s) | < 5 s |
| worker_up | Prometheus could scrape order-worker (1/0) | 1 |
| worker_throughput | orders fulfilled per second | ≈ checkout rate |
| order_failures_by_reason | checkout failures by reason | `payment_declined` and `validation` > 0 is normal |

## Expected background noise — not an incident
- **404** on `/products/{id}` for unknown ids (~3% of product lookups).
- **422** validation errors from malformed client requests (~2% of traffic).
- **402** `Payment declined for order` WARNING logs (~3% of checkouts).
- Occasional single slow request without a p95 shift.
- Harmless deployments (feature flags, page size) with no change in error rate or
  latency afterwards.

A healthy system shows: error_rate ≈ 0, latency_p95 well under 0.5 s,
`db_health_check_up` = 1, `worker_up` = 1, `orders_pending` small and flat, no
ERROR/CRITICAL log patterns and no firing alerts. In that case report
**no incident** instead of forcing a root cause.

## Reading the summaries
`baseline_avg` covers the first ~40% of the window, `recent_avg` the last
quarter. `first_anomalous_at` is the first point deviating clearly from the
baseline. Relative times `T-95s` mean 95 seconds before the window end.
