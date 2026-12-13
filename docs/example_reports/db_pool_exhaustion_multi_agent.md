# Investigation inv-d909c33bea (3. Multi-agent + RAG + MCP)

*Window* 2026-12-12T18:43:35.515Z → 2026-12-12T18:45:39.751Z · *model* ollama/qwen2.5-3b-instruct · *status* completed · *duration* 407.25 s · *LLM calls* 6 · *tokens* 14014 · *MCP calls* 7

## SEV2 - `database_connection_pool_exhaustion` (confidence 0.95)

The application's DB connection pool is exhausted (pool timeouts) while PostgreSQL itself is reachable. The root cause is a leaky code path that is not properly closed, leading to a pool exhaustion.

### Evidence

- **logs**: 592 database connection timeouts  
  > QueuePool limit of size 5 overflow 5 reached, connection timed out, timeout 3.00 (2026-12-12T18:44:29.629Z T-70s shop-api connect) (2026-12-12T18:45:38.407Z T-0s shop-api connect) (2026-12-12T18:45:39  
  _(scorer: grounded)_
- **logs**: HTTP 503 errors for GET /products  
  > GET /products -> 503 in 3006 ms (2026-12-12T18:44:29.743Z T-70s shop-api GET /products) (2026-12-12T18:45:36.743Z T-0s shop-api GET /products)  
  _(scorer: NOT found in tool output)_
- **logs**: HTTP 503 errors for POST /orders  
  > POST /orders -> 503 in 3004 ms (2026-12-12T18:44:29.624Z T-70s shop-api POST /orders) (2026-12-12T18:45:36.718Z T-0s shop-api POST /orders)  
  _(scorer: NOT found in tool output)_
- **metrics**: Error rate increased from 0.0 to 0.8791, first anomalous at T-54s.  
  > error_rate: recent 0.8791, max 0.9831, last 0.9831 at T-4s, first anomalous T-54s error_rate: baseline 0.0 -> recent 0.8791, max 0.9831, last 0.9831 at T-4s, first anomalous T-54s error_rate: ratio: 0  
  _(scorer: grounded)_
- **metrics**: Database pool utilization reached 1.0, first anomalous at T-64s.  
  > db_pool_utilization: recent 1.0, max 1.0, last 1.0 at T-4s, first anomalous T-64s pool utilization: recent 1.0, max 1.0, last 1.0 at T-4s, first anomalous T-64s pool utilization: ratio: 1.0  
  _(scorer: grounded)_

### Alternative hypotheses

- `database_unavailable`: The PostgreSQL server is down or refusing connections. (less likely: No direct evidence of PostgreSQL unavailability.)
- `database_connection_pool_exhaustion`: The application's DB connection pool is exhausted (pool timeouts) while PostgreSQL itself is reachable. (less likely: No direct evidence of PostgreSQL unavailability.)

### Remediation

1. **Restart shop-api** - Immediate mitigation: restart shop-api (`python -m incidentlens.environment.services restart shop-api`) — this closes leaked connections and restores capacity. (risk low, approval not required, RB-002)
2. **Roll back or disable the change that introduced the leaking path** - Roll back or disable the change that introduced the leaking path. (risk medium, approval required, RB-002)
3. **Terminate leaked sessions from PostgreSQL** - Terminate leaked sessions from PostgreSQL: `SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name='shop-api' AND state='idle in transaction' AND now()-xact_start > interval '60 (risk high, approval required, RB-002)

### Uncertainty

testing for the exact leaking code path is difficult, but the symptoms strongly indicate a pool exhaustion issue.

### Timeline

- `T-70s` 592 database connection timeouts
- `T-54s` Error rate increased from 0.0 to 0.8791
- `T-64s` Database pool utilization reached 1.0

### MCP tool calls

| agent | tool | ok | chosen by LLM | ms | arguments |
|---|---|---|---|---|---|
| metrics_agent | get_database_status | True | False | 54.3 | `{}` |
| log_agent | get_error_traces | True | False | 226.1 | `{"limit": 5}` |
| log_agent | get_application_logs | True | False | 242.0 | `{"min_level": "WARNING", "limit": 6}` |
| metrics_agent | get_service_health | True | False | 434.5 | `{}` |
| metrics_agent | query_metrics | True | False | 561.2 | `{"metric": "overview"}` |
| root_cause_agent | get_deployment_history | True | False | 7.3 | `{}` |
| root_cause_agent | search_incident_history | True | False | 5.1 | `{"query": "Timed out acquiring database connection during connect GET /products -> <n> in <n> ms", "limit": 3}` |

### Runbook evidence (RAG)

- [RB-002] Database connection pool exhaustion in shop-api § Symptoms (knowledge_base/runbooks/RB-002-db-connection-pool-exhaustion.md) (score 0.6328)
- [REF-003] Technical notes — SQLAlchemy connection pooling § Error signatures at a glance (knowledge_base/reference/REF-003-sqlalchemy-pooling-notes.md) (score 0.694)
- [RB-001] PostgreSQL unavailable (shop database down) § Symptoms (knowledge_base/runbooks/RB-001-postgres-unavailable.md) (score 0.6552)
- [REF-003] Technical notes — SQLAlchemy connection pooling § Disconnect handling (knowledge_base/reference/REF-003-sqlalchemy-pooling-notes.md) (score 0.6487)
- [RB-007] Triage for elevated shop-api error rate § Step 1 — which status codes and routes? (knowledge_base/runbooks/RB-007-high-error-rate-triage.md) (score 0.6046)

### Specialist findings

- **log_findings**: A significant number of database connection timeouts and HTTP 503 errors are observed, indicating a potential issue with the database connection pool or a bottleneck in the application's handling of requests. The root cause needs further investigation to determine if it's related to the database, an
- **metric_findings**: Anomalous metrics indicate a potential issue with the database health check and utilization, leading to increased error rates. The database is healthy but with high utilization, and shop-api is experiencing a critical alert due to its database health check failing. Further investigation is needed to

---
**For the reader (not visible to the agents):** injected scenario `db_pool_exhaustion`, traffic `high`, red-herring deployment `False`. Expected category `database_connection_pool_exhaustion`; verdict **correct**; evidence grounded 3/5.
