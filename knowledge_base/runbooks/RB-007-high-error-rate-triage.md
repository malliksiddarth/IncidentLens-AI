---
id: RB-007
title: Triage for elevated shop-api error rate
doc_type: runbook
components: [shop-api]
failure_modes: [database_unavailable, database_connection_pool_exhaustion, configuration_error, application_code_bug]
severity: SEV2
last_reviewed: 2026-11-19
references:
  - https://sre.google/sre-book/monitoring-distributed-systems/
---

# Triage for elevated shop-api error rate

## Trigger
`ShopHighErrorRate` (more than 5% of requests returning 5xx for 30 s).

## Step 1 — which status codes and routes?
Query `errors_by_route` (`query_metrics`).
- **503 on all DB-backed routes** → database layer. Go to step 2.
- **500 only on `POST /orders`** → checkout code path; usually a configuration or
  code defect. Check recent deployments (RB-005 / RB-006).
- **502/504 on `POST /orders`** → payment gateway errors/timeouts (RB-003).

## Step 2 — database layer
- Log message `Database error during ...` + `OperationalError: ... Connection
  refused` → PostgreSQL is down (RB-001).
- Log message `Timed out acquiring database connection` + `QueuePool limit ...
  reached` → pool exhaustion while PostgreSQL is healthy (RB-002).
- `get_database_status` decides between the two: `reachable: false` vs.
  reachable with sessions piling up.

## Step 3 — scope and impact
- Is order-worker affected? (`worker_up`, `orders_pending`)
- When did it start? (`first_anomalous_at` of `error_rate`)

## Not an incident
4xx responses are expected background noise (see REF-002): 404 for unknown
product ids, 422 validation errors and 402 declined cards. They are not counted in
`error_rate`, which only considers 5xx.
