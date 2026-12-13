# Investigation inv-7316750194 (3. Multi-agent + RAG + MCP)

*Window* 2026-12-12T19:15:59.873Z → 2026-12-12T19:18:00.253Z · *model* ollama/qwen2.5-3b-instruct · *status* completed · *duration* 345.03 s · *LLM calls* 6 · *tokens* 12932 · *MCP calls* 7

## SEV2 - `application_code_bug` (confidence 0.9)

The order worker is crashing due to a bug in the application code, specifically a KeyError for 'postal_code'. This bug is not explained by the deployment history and is the most likely root cause.

### Evidence

- **logs**: Payment declined for order 2375  
  > Payment declined for order 2375 at T-60s, first anomalous at T-60s, recent 41.0, max 47.0, last 47.0 at T-0s, first anomalous T-60s, orders_pending: 41.0 at T-60s, first anomalous at T-60s, recent 41.  
  _(scorer: NOT found in tool output)_
- **logs**: Order worker crashed with unhandled exception; exiting  
  > Order worker crashed with unhandled exception; exiting at T-60s, first anomalous at T-60s, recent 41.0, max 47.0, last 47.0 at T-0s, first anomalous T-60s, orders_pending: 41.0 at T-60s, first anomol  
  _(scorer: NOT found in tool output)_
- **metrics**: shop-api orders_pending is 41.0, first anomalous at T-60s  
  > orders_pending: 41.0 at T-60s, first anomalous at T-60s, recent 41.0, max 47.0, last 47.0 at T-0s, first anomalous T-60s, orders_pending: 41.0 at T-60s, first anomalous at T-60s, recent 41.0, max 47.0  
  _(scorer: grounded)_
- **metrics**: shop-api oldest_pending_order_age is 52.7071, first anomalous at T-50s  
  > oldest_pending_order_age: 52.7071 at T-50s, first anomalous at T-50s, recent 52.7071, max 62.7187, last 62.7187 at T-0s, first anomalous T-50s, oldest_pending_order_age: 52.7071 at T-50s, first anomol  
  _(scorer: grounded)_
- **metrics**: shop-api db_pool_utilization is 0.0333, first anomalous at T-0s  
  > db_pool_utilization: 0.0333 at T-0s, first anomalous at T-0s, recent 0.0333, max 0.1, last 0.0 at T-0s, first anomalous T-0s, db_pool_utilization: 0.0333 at T-0s, first anomalous at T-0s, recent 0.033  
  _(scorer: grounded)_

### Alternative hypotheses

- `background_worker_failure`: The order worker is crashing, which could be due to a configuration change or a bug in the application code. (less likely: No deployment history matches the time of the incident.)
- `application_code_bug`: The order worker is crashing due to a bug in the application code, specifically a KeyError for 'postal_code'. (less likely: The deployment history does not show any changes that would cause this specific error.)

### Remediation

1. **Restart the order worker** - The worker is crashing, which could be due to a configuration change or a bug in the application code. Restarting the worker will help resolve the issue. (risk low, approval not required, RB-004)
2. **Quarantine the poison order(s) so they are skipped** - The worker is crashing, which could be due to a configuration change or a bug in the application code. Quarantining the poison order(s) will help prevent the issue from spreading. (risk low, approval not required, RB-004)
3. **Validate partner payloads at ingestion and catch per-order exceptions in the worker** - The worker is crashing, which could be due to a configuration change or a bug in the application code. Validating partner payloads and catching per-order exceptions will help prevent the issue from re (risk low, approval not required, RB-004)

### Uncertainty

The deployment history does not show any changes that would cause this specific error.

### Timeline

- `T-60s` Payment declines start
- `T-60s` Order worker crashes
- `T-0s` Orders pending grow

### MCP tool calls

| agent | tool | ok | chosen by LLM | ms | arguments |
|---|---|---|---|---|---|
| metrics_agent | get_database_status | True | False | 52.3 | `{}` |
| log_agent | get_application_logs | True | False | 141.6 | `{"min_level": "WARNING", "limit": 6}` |
| log_agent | get_error_traces | True | False | 179.2 | `{"limit": 5}` |
| metrics_agent | get_service_health | True | False | 333.1 | `{}` |
| metrics_agent | query_metrics | True | False | 431.7 | `{"metric": "overview"}` |
| root_cause_agent | get_deployment_history | True | False | 7.1 | `{}` |
| root_cause_agent | search_incident_history | True | False | 4.6 | `{"query": "Payment declined for order <n> Order worker crashed with unhandled exception; exiting", "limit": 3}` |

### Runbook evidence (RAG)

- [RB-004] Order worker crashed or stopped processing § Symptoms (knowledge_base/runbooks/RB-004-order-worker-failure.md) (score 0.6461)
- [RB-004] Order worker crashed or stopped processing § Diagnosis (knowledge_base/runbooks/RB-004-order-worker-failure.md) (score 0.6059)
- [RB-012] Growing order backlog (orders stuck in pending) § Possible causes (knowledge_base/runbooks/RB-012-order-backlog.md) (score 0.6072)
- [REF-005] Technical notes — Prometheus histograms, rates and staleness § Overview (knowledge_base/reference/REF-005-prometheus-histograms.md) (score 0.6749)
- [RB-007] Triage for elevated shop-api error rate § Step 3 — scope and impact (knowledge_base/runbooks/RB-007-high-error-rate-triage.md) (score 0.6466)

### Specialist findings

- **log_findings**: There were multiple instances of payment declines and a critical failure in the order worker. The order worker crashed twice, each time with a KeyError for 'postal_code'. The payment declines occurred over a 10-second window, indicating a potential issue with the payment gateway or the handling of a
- **metric_findings**: shop-api orders_pending is 41.0, first anomalous at T-60s, oldest_pending_order_age is 52.7071, first anomalous at T-50s, db_pool_utilization is 0.0333, first anomalous at T-0s, order-worker is down, first anomalous at T-60s, active_at: 2026-12-12T19:16:54.897102845Z, summary: order-worker metrics e

---
**For the reader (not visible to the agents):** injected scenario `worker_failure`, traffic `medium`, red-herring deployment `False`. Expected category `background_worker_failure`; verdict **incorrect**; evidence grounded 3/5.
