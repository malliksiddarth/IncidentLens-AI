---
id: REF-003
title: Technical notes — SQLAlchemy connection pooling
doc_type: reference
components: [shop-api, database]
failure_modes: [database_connection_pool_exhaustion, database_unavailable]
last_reviewed: 2026-11-12
references:
  - https://docs.sqlalchemy.org/en/20/core/pooling.html
  - https://docs.sqlalchemy.org/en/20/errors.html#error-3o7r
  - https://docs.sqlalchemy.org/en/20/core/pooling.html#disconnect-handling-pessimistic
---

# Technical notes — SQLAlchemy connection pooling

These are original summary notes; consult the official SQLAlchemy documentation
linked above for authoritative details.

## QueuePool behaviour
- `pool_size` connections are kept open; up to `max_overflow` extra connections
  are created under load and closed when returned.
- When `pool_size + max_overflow` connections are checked out, a caller blocks for
  up to `pool_timeout` seconds and then receives `sqlalchemy.exc.TimeoutError`
  ("QueuePool limit of size N overflow M reached, connection timed out"). The
  SQLAlchemy error reference code for this is `3o7r`.
- A connection is returned to the pool when the `Connection`/`Session` is closed.
  Code that calls `engine.connect()` without closing (or keeps a reference in a
  long-lived object) *leaks* the connection.

## Disconnect handling
- `pool_pre_ping=True` tests a connection with a lightweight ping on checkout and
  transparently replaces dead connections, e.g. after a database restart.
- If the database is down, checkout raises `OperationalError` immediately
  (connection refused) — not `TimeoutError`.

## Error signatures at a glance
| Error | Meaning |
|---|---|
| `TimeoutError: QueuePool limit … reached` | pool exhausted, DB may be fine |
| `OperationalError: … Connection refused` | DB not listening |
| `OperationalError: … password authentication failed` | credentials/config |
| `OperationalError: … timeout expired` | network or overloaded DB |
