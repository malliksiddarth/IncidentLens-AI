---
id: RB-012
title: Growing order backlog (orders stuck in pending)
doc_type: runbook
components: [order-worker, database]
failure_modes: [background_worker_failure, database_unavailable]
severity: SEV3
last_reviewed: 2026-11-21
references:
  - https://www.postgresql.org/docs/16/sql-select.html#SQL-FOR-UPDATE-SHARE
---

# Growing order backlog (orders stuck in pending)

## Trigger
`OrderBacklogGrowing` — `oldest_pending_order_age` above 60 s.

## Normal behaviour
At normal load `orders_pending` stays below ~10 and orders are fulfilled within
1–2 seconds of creation.

## Possible causes
1. **Worker not running** — `worker_up` = 0, worker logs stopped, CRITICAL crash
   log → RB-004.
2. **Database unavailable** — worker logs `Failed to poll order queue:
   OperationalError`, `shop_db_up` = 0 → RB-001. Note the backlog gauge itself is
   reported by shop-api and stops updating when the DB is down.
3. **Worker too slow** — worker up, `worker_throughput` > 0 but lower than the
   order creation rate (`checkout_rate`). Scale out the worker.

## Remediation
Follow the runbook of the identified cause, then confirm the backlog drains
(`orders_pending` decreasing, `oldest_pending_order_age` resetting).
