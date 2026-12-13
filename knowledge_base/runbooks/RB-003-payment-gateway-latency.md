---
id: RB-003
title: Slow checkout caused by payment gateway latency
doc_type: runbook
components: [payment-gateway, shop-api]
failure_modes: [downstream_dependency_latency]
severity: SEV2
last_reviewed: 2026-11-18
references:
  - https://opentelemetry.io/docs/concepts/signals/traces/
  - https://www.python-httpx.org/advanced/timeouts/
  - https://prometheus.io/docs/practices/histograms/
---

# Slow checkout caused by payment gateway latency

## When to use this runbook
`POST /orders` calls the external PayFlow gateway synchronously
(`payment.authorize` span, `POST /v1/authorizations`) before the order is stored.
When the provider degrades, checkout latency rises while the rest of the API is
normal. We do not control the gateway — we can only mitigate on our side.

## Symptoms
- `latency_p95` rises (often 2–4 s) and `latency_p95_by_route` shows the increase
  only on `/orders` (POST); `/products` routes stay fast.
- `payment_gateway_latency_p95` rises from a ~0.1 s baseline to seconds.
- shop-api logs WARNING `Slow payment gateway response: <n> ms (threshold 1000 ms)`;
  slow requests are also logged as `POST /orders -> 201 in <n> ms` at WARNING.
- `error_rate` usually stays low: requests are slow but succeed. If latency
  exceeds the 5 s client timeout you also see `Payment gateway request timed out`
  and 504 responses.
- Traces: in `slowest_traces` the child span `payment.authorize` (and the httpx
  `POST` client span) accounts for most (>80%) of the request duration.
- Database metrics are normal: `db_pool_utilization` low, `shop_db_up` = 1.

## Diagnosis
1. Use `get_error_traces` and inspect `child_breakdown_ms` of the slowest traces.
   If `payment.authorize` dominates, the dependency is the bottleneck. If time is
   spent in `connect` / SQL spans instead, see RB-002 or RB-009.
2. Query `payment_gateway_latency_p95` and check its `first_anomalous_at`
   against the start of the checkout slowdown.
3. Check `get_deployment_history`: a timeout or client change on our side can
   look similar.
4. Check the provider's status page / support channel.

## Remediation
1. Communicate: checkout is slow, browsing is unaffected.
2. Contact the payment provider and open a ticket with trace ids and timings.
3. Keep the client timeout bounded (`payment.timeout_seconds`, default 5 s); do
   not raise it — that ties up request threads longer.
4. If the provider offers a secondary region/endpoint, fail over via a config
   deployment (requires approval).
5. Consider enabling queued (asynchronous) authorization for low-risk orders.

## Safety notes
- Retrying payment authorizations aggressively can double-charge customers; only
  retry idempotent calls with an idempotency key.
- Restarting shop-api or the database does not fix third-party latency.
