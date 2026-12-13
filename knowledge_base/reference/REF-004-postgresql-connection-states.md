---
id: REF-004
title: Technical notes — PostgreSQL session states (pg_stat_activity)
doc_type: reference
components: [database]
failure_modes: [database_connection_pool_exhaustion, database_lock_contention]
last_reviewed: 2026-11-12
references:
  - https://www.postgresql.org/docs/16/monitoring-stats.html#MONITORING-PG-STAT-ACTIVITY-VIEW
  - https://www.postgresql.org/docs/16/runtime-config-client.html#GUC-IDLE-IN-TRANSACTION-SESSION-TIMEOUT
---

# Technical notes — PostgreSQL session states

Original summary notes; see the PostgreSQL 16 documentation for the full
definitions.

| state | meaning | typical cause |
|---|---|---|
| `active` | executing a query | normal; many long-running ones → slow queries/locks |
| `idle` | connected, waiting for a command | pooled connections at rest |
| `idle in transaction` | inside an open transaction, doing nothing | application forgot to commit/rollback/close — connection leak |
| `idle in transaction (aborted)` | transaction failed, not rolled back | error handling bug |

## What to look for
- A pile-up of `idle in transaction` sessions from one `application_name` with
  increasing `xact_start` age is the database-side fingerprint of a connection
  leak in that application.
- `wait_event_type = 'Lock'` identifies sessions blocked on locks.
- `pg_postmaster_start_time()` shows when the server last started — a very recent
  start time indicates a restart or crash recovery.

## Protective settings
`idle_in_transaction_session_timeout` terminates sessions that stay idle in a
transaction too long; `statement_timeout` and `lock_timeout` bound query time.
