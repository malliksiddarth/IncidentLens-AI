---
id: RB-008
title: Triage for elevated shop-api latency
doc_type: runbook
components: [shop-api, payment-gateway, database]
failure_modes: [downstream_dependency_latency, database_connection_pool_exhaustion, resource_saturation]
severity: SEV3
last_reviewed: 2026-11-19
references:
  - https://prometheus.io/docs/practices/histograms/#quantiles
  - https://opentelemetry.io/docs/concepts/signals/traces/#span-events
---

# Triage for elevated shop-api latency

## Trigger
`ShopHighLatencyP95` (p95 above 1 s for 30 s).

## Decision tree
1. **Which routes are slow?** Query `latency_p95_by_route`.
   - Only `/orders` (POST) → checkout dependencies. Continue with step 2.
   - All routes → shared resource (database pool, CPU). Go to step 3.
2. **Checkout only** — open `get_error_traces` → `slowest_traces`:
   - `payment.authorize` dominates the child breakdown → payment gateway latency
     (RB-003). Confirm with `payment_gateway_latency_p95`.
   - SQL / `connect` spans dominate → database (step 3).
3. **All routes** —
   - Durations cluster at ~3 s and requests fail with 503 → the 3 s pool timeout;
     the pool is exhausted (RB-002).
   - Slow but successful SQL spans, sessions waiting on locks → RB-009.
   - High CPU / memory on the host → RB-010.

## Signals that are *not* latency incidents
- A single slow request (one trace) without a p95 shift.
- Brief p95 spikes right after a restart while connection pools warm up.
