# Example investigation reports

Verbatim outputs of the `multi_agent` configuration from benchmark run `main-20261212T181357Z` (first repetition of each
scenario). They were **not** selected for quality: correct and incorrect reports are both here. They illustrate
what the system produces; the aggregate numbers are in [results/EVALUATION_REPORT.md](../../results/EVALUATION_REPORT.md).

| Scenario | Predicted category | Verdict | Evidence grounded | Duration (s) | Report |
|---|---|---|---|---|---|
| db_outage | `database_unavailable` | correct | 3/4 | 344.47 | [db_outage_multi_agent.md](db_outage_multi_agent.md) |
| db_pool_exhaustion | `database_connection_pool_exhaustion` | correct | 3/5 | 407.25 | [db_pool_exhaustion_multi_agent.md](db_pool_exhaustion_multi_agent.md) |
| healthy | `downstream_dependency_latency` | incorrect | 3/5 | 375.93 | [healthy_multi_agent.md](healthy_multi_agent.md) |
| high_latency | `downstream_dependency_latency` | correct | 0/5 | 338.99 | [high_latency_multi_agent.md](high_latency_multi_agent.md) |
| invalid_config | `downstream_dependency_latency` | incorrect | 5/5 | 392.01 | [invalid_config_multi_agent.md](invalid_config_multi_agent.md) |
| worker_failure | `application_code_bug` | incorrect | 3/5 | 345.03 | [worker_failure_multi_agent.md](worker_failure_multi_agent.md) |
