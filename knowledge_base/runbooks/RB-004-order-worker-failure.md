---
id: RB-004
title: Order worker crashed or stopped processing
doc_type: runbook
components: [order-worker]
failure_modes: [background_worker_failure]
severity: SEV2
last_reviewed: 2026-11-21
references:
  - https://prometheus.io/docs/concepts/jobs_instances/#automatically-generated-labels-and-time-series
  - https://www.postgresql.org/docs/16/sql-select.html#SQL-FOR-UPDATE-SHARE
---

# Order worker crashed or stopped processing

## When to use this runbook
The `order-worker` process polls `orders` for `pending` rows (`FOR UPDATE SKIP
LOCKED`, batches of 20), builds a shipping label, reserves stock and marks orders
`fulfilled`. If it dies, customers can still place orders (the API is healthy) but
nothing gets fulfilled.

## Symptoms
- `worker_up` (`up{job="order-worker"}`) drops to 0 and `OrderWorkerDown` fires;
  `get_service_health` shows the `order-worker` scrape target as `down` with a
  connection-refused error and a growing `order_worker_last_heartbeat_age_s`.
- `orders_pending` grows steadily and `oldest_pending_order_age` increases
  (`OrderBacklogGrowing`).
- `worker_throughput` falls to zero / no data.
- order-worker logs end with CRITICAL `Order worker crashed with unhandled
  exception; exiting` plus a stack trace, and then no further worker logs
  (`last_log_seen_by_service` for order-worker stops advancing).
- shop-api `error_rate` and latency are normal.

## Diagnosis
1. Read the crash stack trace (`get_application_logs` with
   `service="order-worker"`, `min_level="ERROR"`). A `KeyError` inside
   `build_shipping_label` means an order has a malformed `shipping_address`
   (for example `zip` instead of `postal_code` from a partner import).
2. Identify the poison order: it stays `pending` and is retried first after every
   restart, so the worker will crash again (crash loop).
   `SELECT id, source, shipping_address FROM orders WHERE status='pending' AND NOT (shipping_address::jsonb ? 'postal_code');`
3. If instead the logs show `Failed to poll order queue: OperationalError`, the
   worker is alive but the database is down — see RB-001.

## Remediation
1. Quarantine the poison order(s) so they are skipped:
   `UPDATE orders SET status='failed' WHERE id=<id>;` (record the id for the
   partner-integration team).
2. Restart the worker: `python -m incidentlens.environment.services restart order-worker`.
3. Confirm `worker_up` = 1, `worker_throughput` > 0 and `orders_pending` drains.
4. Follow-up: validate partner payloads at ingestion, and catch per-order
   exceptions in the worker so one bad record cannot stop the queue
   (dead-letter the order instead).

## Safety notes
- Restarting the worker without quarantining the bad order causes an immediate
  repeat crash.
- Never bulk-delete pending orders; they are paid customer orders.
