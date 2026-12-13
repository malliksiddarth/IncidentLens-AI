---
id: RB-001
title: PostgreSQL unavailable (shop database down)
doc_type: runbook
components: [database, shop-api, order-worker]
failure_modes: [database_unavailable]
severity: SEV1
last_reviewed: 2026-11-20
references:
  - https://www.postgresql.org/docs/16/app-pg-isready.html
  - https://www.postgresql.org/docs/16/server-start.html
  - https://docs.sqlalchemy.org/en/20/core/pooling.html#dealing-with-disconnects
---

# PostgreSQL unavailable (shop database down)

## When to use this runbook
Use it when the shop database (`incidentlens-postgres`, port 5432) does not accept
connections at all. Both `shop-api` and `order-worker` depend on it, so the blast
radius is the whole platform: catalog, checkout, order status and fulfilment.

## Symptoms
- `shop_db_up` drops to 0 and the alert `ShopDatabaseHealthCheckFailing` fires.
- `error_rate` jumps sharply (often above 0.9) on every route that touches the
  database; responses are `503 database unavailable` and fail fast (low latency).
- shop-api logs: `Database error during list_products` / `get_product` /
  `create_order` with `sqlalchemy.exc.OperationalError` and the libpq message
  `connection to server at "127.0.0.1", port 5432 failed: Connection refused`.
- shop-api logs `Database health check failed: OperationalError` every 5 seconds.
- order-worker logs `Failed to poll order queue: OperationalError` with backoff,
  but the worker process stays up (its metrics target remains `up`).
- Traces show error spans named `connect` with `OperationalError`.

## Diagnosis
1. Call `get_database_status`. If `reachable` is false and the error says
   *connection refused* or *could not connect*, the server is down or not
   listening. If it is reachable, this runbook does not apply — see RB-002
   (pool exhaustion) or RB-009 (slow queries and locks).
2. Distinguish from *authentication* failures (`password authentication failed`),
   which point to a credentials/config change — see RB-005.
3. Check `get_deployment_history` for database maintenance or config changes.
4. Check the container: `docker compose ps postgres` and
   `docker compose logs --tail 50 postgres` (look for shutdown requests, OOM
   kills, disk-full errors such as `No space left on device`).

## Remediation
1. Start the database: `docker compose start postgres` (or restart the managed
   instance). Wait until `pg_isready -h 127.0.0.1 -U shop` reports *accepting
   connections*.
2. The API pool uses `pool_pre_ping=True`, so stale connections are replaced
   automatically; restarting shop-api is not normally required.
3. Confirm recovery: `shop_db_up` returns to 1, `error_rate` falls to baseline and
   shop-api logs `Database connectivity restored`.
4. The order-worker resumes polling by itself; watch `orders_pending` drain.
5. If the database crashed (OOM, disk full), fix the underlying resource issue
   before restarting, otherwise it will fail again.

## Safety notes
- Do **not** delete the data volume (`pgdata`) to "fix" a failing start.
- Restarting application services does not help while the database is down and
  only adds noise to the timeline.
