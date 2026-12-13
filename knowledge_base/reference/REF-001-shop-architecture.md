---
id: REF-001
title: Shop platform architecture overview
doc_type: reference
components: [shop-api, order-worker, database, payment-gateway, configuration, deployment]
failure_modes: []
last_reviewed: 2026-11-25
references:
  - https://fastapi.tiangolo.com/
  - https://docs.sqlalchemy.org/en/20/
---

# Shop platform architecture overview

## Components
| Component | Runs as | Port | Depends on |
|---|---|---|---|
| shop-api | FastAPI/uvicorn process | 8000 | PostgreSQL, payment gateway, runtime config |
| order-worker | Python process | 9101 (metrics) | PostgreSQL |
| PostgreSQL 16 | container `incidentlens-postgres` | 5432 | volume `pgdata` |
| PayFlow payment gateway | external provider (mocked) | 8001 | — |
| Prometheus | container | 9090 | scrapes shop-api and order-worker every 5 s |

## Request flows
- **Browse**: `GET /products`, `GET /products/{id}` → one SQL query each.
- **Checkout**: `POST /orders` → load products + check stock (SQL) → compute
  tax/shipping from runtime config (`pricing.*`) → authorize payment
  (`payment.authorize` span, HTTP call to PayFlow, timeout `payment.timeout_seconds`)
  → insert order with status `pending` → 201.
- **Fulfilment** (asynchronous): order-worker claims `pending` orders with
  `SELECT … FOR UPDATE SKIP LOCKED`, builds the shipping label from
  `shipping_address` (`street`, `city`, `postal_code`, `country`), reserves stock and
  sets status `fulfilled`.
- **Order status**: `GET /orders/{id}`.

## Connection management
shop-api: SQLAlchemy QueuePool `pool_size=5`, `max_overflow=5`, `pool_timeout=3 s`,
`pool_pre_ping=True`. order-worker: its own pool of 2. PostgreSQL
`max_connections=60`. Each connection sets `application_name` (`shop-api`,
`order-worker`) so sessions can be attributed in `pg_stat_activity`.

## Runtime configuration and deployments
`data/runtime/app_config.json` is hot-reloaded by shop-api (checked every second).
It is changed only by the deployment tool, which appends every change (`config`,
`rollback`, `release`) to the deployment history with `changed_keys`, author and
message.

## Telemetry
- Logs: JSON lines per service with `trace_id`/`span_id`, exception type, message
  and stack trace.
- Traces: OpenTelemetry spans (FastAPI server spans, SQLAlchemy `connect`/query
  spans, httpx client spans, `payment.authorize`, `worker.process_batch`,
  `worker.process_order`).
- Metrics: Prometheus (see REF-002 for the catalogue and normal ranges).
- Health: `GET /health` reports database and payment-gateway checks and the loaded
  config version.
