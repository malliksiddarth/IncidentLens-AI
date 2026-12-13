---
id: RB-002
title: Database connection pool exhaustion in shop-api
doc_type: runbook
components: [shop-api, database]
failure_modes: [database_connection_pool_exhaustion]
severity: SEV2
last_reviewed: 2026-11-20
references:
  - https://docs.sqlalchemy.org/en/20/core/pooling.html
  - https://docs.sqlalchemy.org/en/20/errors.html#error-3o7r
  - https://www.postgresql.org/docs/16/monitoring-stats.html#MONITORING-PG-STAT-ACTIVITY-VIEW
---

# Database connection pool exhaustion in shop-api

## When to use this runbook
shop-api uses a SQLAlchemy `QueuePool` with `pool_size=5`, `max_overflow=5`
(10 connections max) and `pool_timeout=3s`. When every pooled connection is
checked out and not returned, new requests wait 3 seconds and then fail.
PostgreSQL itself is healthy in this situation.

## Symptoms
- shop-api logs `Timed out acquiring database connection during <operation>` with
  `sqlalchemy.exc.TimeoutError: QueuePool limit of size 5 overflow 5 reached,
  connection timed out, timeout 3.00`.
- `db_pool_checked_out` sits at 10 and `db_pool_utilization` is 1.0.
- Failing requests take ~3 s (the pool timeout), so `latency_p95` rises to ~3 s
  **and** `error_rate` rises at the same time (503 `database busy`).
- `shop_db_up` may drop to 0 because the health check also cannot get a pooled
  connection — but `get_database_status` shows PostgreSQL **reachable**.
- `get_database_status` shows many `shop-api` sessions in state
  `idle in transaction` with a growing `oldest_transaction_age_s`; these are
  connections held open by application code that never committed/closed.
- order-worker is unaffected (it has its own pool).

## Diagnosis
1. Confirm PostgreSQL is reachable with `get_database_status` (rules out RB-001).
2. Compare `connections_by_application_and_state`: a leak shows up as
   `idle in transaction` sessions from `shop-api` equal to the pool limit.
   Many `active` sessions with long-running queries instead point to slow
   queries/locks (RB-009).
3. Use `get_error_traces` and the stack traces in `get_application_logs`
   (`search="QueuePool"`) to find the code path that checks out connections —
   look for helpers that open a dedicated `engine.connect()` outside the request
   session (for example a stock-snapshot helper in `inventory.py`).
4. Check `get_deployment_history` for a release or flag that enabled a new code
   path shortly before the first timeout.

## Remediation
1. Immediate mitigation: restart shop-api
   (`python -m incidentlens.environment.services restart shop-api`) — this closes
   leaked connections and restores capacity. Expect the problem to return if the
   leaking code path is still active.
2. Roll back or disable the change that introduced the leaking path.
3. Optionally terminate leaked sessions from PostgreSQL:
   `SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name='shop-api' AND state='idle in transaction' AND now()-xact_start > interval '60 seconds';`
   (requires approval — it kills sessions).
4. Long-term: always use context managers (`with engine.connect()`), set
   `idle_in_transaction_session_timeout` in PostgreSQL, and alert on
   `db_pool_utilization > 0.8`.

## Safety notes
- Increasing `pool_size` only delays exhaustion when connections leak.
- Do not restart PostgreSQL: it is healthy and a restart drops every client.
