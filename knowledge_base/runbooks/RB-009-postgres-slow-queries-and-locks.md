---
id: RB-009
title: Slow queries and lock contention in PostgreSQL
doc_type: runbook
components: [database]
failure_modes: [database_lock_contention]
severity: SEV3
last_reviewed: 2026-11-10
references:
  - https://www.postgresql.org/docs/16/explicit-locking.html
  - https://www.postgresql.org/docs/16/view-pg-locks.html
  - https://www.postgresql.org/docs/16/runtime-config-client.html#GUC-STATEMENT-TIMEOUT
---

# Slow queries and lock contention in PostgreSQL

## Symptoms
- SQL spans (`SELECT shop`, `UPDATE shop`) dominate slow traces.
- `get_database_status` shows `active` sessions with long `oldest_transaction_age_s`
  and a non-zero `sessions_waiting_on_locks`.
- Latency rises on all DB-backed routes; errors appear only if requests time out.

## Diagnosis
- Find blockers: `SELECT pid, pg_blocking_pids(pid), wait_event_type, left(query,80) FROM pg_stat_activity WHERE wait_event_type='Lock';`
- Identify long transactions from maintenance jobs or manual sessions.
- Check whether a migration (`ALTER TABLE`) is holding an `ACCESS EXCLUSIVE` lock.

## Remediation
- Cancel the blocking query first (`pg_cancel_backend(pid)`), terminate only if
  needed (`pg_terminate_backend(pid)`, requires approval).
- Add `statement_timeout` / `lock_timeout` to maintenance sessions.

## How this differs from pool exhaustion (RB-002)
Pool exhaustion from a leak shows `idle in transaction` sessions doing nothing;
lock contention shows `active` sessions waiting on locks.
