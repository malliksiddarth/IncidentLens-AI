# Investigation inv-63d7777516 (3. Multi-agent + RAG + MCP)

*Window* 2026-12-12T18:28:46.524Z → 2026-12-12T18:30:46.736Z · *model* ollama/qwen2.5-3b-instruct · *status* completed · *duration* 344.47 s · *LLM calls* 6 · *tokens* 13167 · *MCP calls* 8

## SEV2 - `database_unavailable` (confidence 0.95)

The PostgreSQL server is down or refusing connections, causing the database pool to exhaust and shop-api to fail to connect.

### Evidence

- **logs**: 382 OperationalError during connect  
  > (psycopg2.OperationalError) connection to server at "127.0.0.1", port 5432 failed: Connection refused Is the server running on that host and accepting TCP/IP connections? (2026-12-12T18:29:36.760Z T-6  
  _(scorer: grounded)_
- **logs**: 172 GET /products -> 503 in <n> ms  
  > GET /products -> 503 in 8 ms (2026-12-12T18:29:36.767Z T-69s)  
  _(scorer: grounded)_
- **logs**: 70 POST /orders -> 503 in <n> ms  
  > POST /orders -> 503 in 7 ms (2026-12-12T18:29:37.100Z T-69s)  
  _(scorer: NOT found in tool output)_
- **metrics**: shop-api cannot complete its database health check  
  > active_alerts: ["ShopDatabaseHealthCheckFailing", "state": "firing", "severity": "critical", "service": "shop-api", "active_at": "2026-12-12T18:29:44.897102845Z", "summary": "shop-api cannot complete\  
  _(scorer: grounded)_

### Alternative hypotheses

- `database_unavailable`: The PostgreSQL server is down or refusing connections, causing the database pool to exhaust and shop-api to fail to connect. (less likely: No evidence of a persistent network issue or DNS failure.)
- `database_connection_pool_exhaustion`: The application's DB connection pool is exhausted, leading to frequent 503 errors and database health check failures. (less likely: No evidence of a sudden increase in traffic or a known configuration change that would cause a pool exhaustion.)

### Remediation

1. **Restart shop-api service** - Immediate mitigation: restart shop-api to close leaked connections and restore capacity. (risk low, approval not required, RB-002)
2. **Roll back or disable the change that introduced the leaking path** - Roll back or disable the change that introduced the leaking path to prevent the issue from recurring. (risk medium, approval required, RB-002)
3. **Terminate leaked sessions from PostgreSQL** - Terminate leaked sessions from PostgreSQL to free up resources and prevent future pool exhaustion. (risk high, approval required, RB-002)

### Uncertainty

No evidence of a sudden increase in traffic or a known configuration change that would cause a pool exhaustion.

### Timeline

- `T-6s after the incident` 2026-12-12T18:29:36.760Z
- `T-69s after the incident` 2026-12-12T18:29:36.767Z
- `T-1439s after the event` 2026-12-12T18:29:44.897Z

### MCP tool calls

| agent | tool | ok | chosen by LLM | ms | arguments |
|---|---|---|---|---|---|
| metrics_agent | get_database_status | True | False | 31.9 | `{}` |
| log_agent | get_application_logs | True | False | 131.5 | `{"min_level": "WARNING", "limit": 6}` |
| log_agent | get_error_traces | True | False | 169.0 | `{"limit": 5}` |
| metrics_agent | get_service_health | True | False | 351.1 | `{}` |
| metrics_agent | query_metrics | True | False | 544.3 | `{"metric": "overview"}` |
| metrics_agent | query_metrics | True | True | 26.0 | `{"metric": "db_pool_utilization", "step": "1m"}` |
| root_cause_agent | get_deployment_history | True | False | 4.4 | `{}` |
| root_cause_agent | search_incident_history | True | False | 3.3 | `{"query": "Database error during connect GET /products -> <n> in <n> ms", "limit": 3}` |

### Runbook evidence (RAG)

- [RB-001] PostgreSQL unavailable (shop database down) § Symptoms (knowledge_base/runbooks/RB-001-postgres-unavailable.md) (score 0.7039)
- [RB-002] Database connection pool exhaustion in shop-api § Symptoms (knowledge_base/runbooks/RB-002-db-connection-pool-exhaustion.md) (score 0.6097)
- [RB-001] PostgreSQL unavailable (shop database down) § When to use this runbook (knowledge_base/runbooks/RB-001-postgres-unavailable.md) (score 0.6009)
- [REF-003] Technical notes — SQLAlchemy connection pooling § Error signatures at a glance (knowledge_base/reference/REF-003-sqlalchemy-pooling-notes.md) (score 0.5865)
- [RB-007] Triage for elevated shop-api error rate § Step 2 — database layer (knowledge_base/runbooks/RB-007-high-error-rate-triage.md) (score 0.6213)

### Specialist findings

- **log_findings**: The shop-api service is experiencing frequent database connection failures and HTTP 503 errors, likely due to a persistent issue with the PostgreSQL connection. The error patterns suggest a common issue affecting both product retrieval and order processing operations, indicating a potential backend,
- **metric_findings**: shop-api is experiencing a critical database health check failure, with no database pool utilization and a connection error. The service health is up, but the database is unreachable. The oldest pending order is 0 seconds old, indicating no new orders are being processed. The error rate is at 93.93%

---
**For the reader (not visible to the agents):** injected scenario `db_outage`, traffic `medium`, red-herring deployment `False`. Expected category `database_unavailable`; verdict **correct**; evidence grounded 3/4.
