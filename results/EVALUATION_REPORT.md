# IncidentLens AI - Benchmark Report

_Generated 2026-12-12 22:36 UTC from main-20261212T181357Z.jsonl, model-1.5b-20261212T210706Z.jsonl. Main tables: 36 investigations with qwen2.5-3b-instruct; the model comparison adds 6 with other models._

**Status of these numbers:** measured on a single 4 vCPU / 15 GB RAM machine without a GPU, against real faults injected into the local prototype. Sample sizes are small; 95% Wilson intervals are shown for accuracy. Nothing here is extrapolated or estimated.

Models: qwen2.5-1.5b-instruct, qwen2.5-3b-instruct (local via Ollama, Q4_K_M GGUF). API cost of local inference: $0.

## Configuration comparison

| Metric | 1. Single LLM + telemetry | 2. Single LLM + RAG + MCP | 3. Multi-agent + RAG + MCP |
|---|---|---|---|
| Investigations | 12 | 12 | 12 |
| Root-cause accuracy | 58% | 50% | 50% |
|   95% CI low | 32% | 25% | 25% |
|   95% CI high | 81% | 75% | 75% |
| Fault detected (fault scenarios) | 100% | 100% | 100% |
| False-positive rate (healthy scenario) | 100% | 100% | 100% |
| Evidence grounded in tool output | 82% | 79% | 70% |
| Unsupported evidence claims / run | 0.75 | 0.92 | 1.42 |
| Evidence relevant to injected fault | 29% | 37% | 32% |
| Expected runbook retrieved | n/a | 83% | 75% |
| Runbook MRR | n/a | 0.53 | 0.65 |
| MCP tool-call success | n/a | 100% | 100% |
| LLM-chosen tool calls / run | 0.00 | 0.00 | 0.17 |
| Latency mean (s) | 135.68 | 200.49 | 342.98 |
| Latency p95 (s) | 234.43 | 245.24 | 407.25 |
| LLM calls / run | 1.00 | 2.00 | 6.00 |
| Tokens / run (prompt+completion) | 3652.17 | 9698.75 | 12830.58 |
| Failed runs | 0 | 0 | 0 |
| Degraded runs (an agent fell back) | 0 | 0 | 0 |
| Mean self-reported confidence when wrong | 0.78 | 0.82 | 0.79 |

![quality_by_config.png](charts/quality_by_config.png)

![latency_tokens_by_config.png](charts/latency_tokens_by_config.png)

![accuracy_by_scenario.png](charts/accuracy_by_scenario.png)

![model_comparison.png](charts/model_comparison.png)

## Accuracy by scenario

| Scenario | Config | n | Accuracy | Grounded evidence | Mean latency (s) | Typical wrong answers |
|---|---|---|---|---|---|---|
| db_outage | 1. Single LLM + telemetry | 2 | 50% | 86% | 133 | database_connection_pool_exhaustion x1 |
| db_pool_exhaustion | 1. Single LLM + telemetry | 2 | 100% | 100% | 177 | - |
| healthy | 1. Single LLM + telemetry | 2 | 0% | 80% | 114 | downstream_dependency_latency x2 |
| high_latency | 1. Single LLM + telemetry | 2 | 100% | 80% | 130 | - |
| invalid_config | 1. Single LLM + telemetry | 2 | 0% | 67% | 126 | application_code_bug x2 |
| worker_failure | 1. Single LLM + telemetry | 2 | 100% | 86% | 134 | - |
| db_outage | 2. Single LLM + RAG + MCP | 2 | 0% | 100% | 202 | database_connection_pool_exhaustion x2 |
| db_pool_exhaustion | 2. Single LLM + RAG + MCP | 2 | 100% | 80% | 220 | - |
| healthy | 2. Single LLM + RAG + MCP | 2 | 0% | 100% | 218 | downstream_dependency_latency x2 |
| high_latency | 2. Single LLM + RAG + MCP | 2 | 100% | 57% | 207 | - |
| invalid_config | 2. Single LLM + RAG + MCP | 2 | 0% | 100% | 187 | application_code_bug x2 |
| worker_failure | 2. Single LLM + RAG + MCP | 2 | 100% | 40% | 169 | - |
| db_outage | 3. Multi-agent + RAG + MCP | 2 | 100% | 89% | 313 | - |
| db_pool_exhaustion | 3. Multi-agent + RAG + MCP | 2 | 100% | 70% | 370 | - |
| healthy | 3. Multi-agent + RAG + MCP | 2 | 0% | 80% | 324 | downstream_dependency_latency x2 |
| high_latency | 3. Multi-agent + RAG + MCP | 2 | 100% | 12% | 309 | - |
| invalid_config | 3. Multi-agent + RAG + MCP | 2 | 0% | 100% | 373 | downstream_dependency_latency x1, application_code_bug x1 |
| worker_failure | 3. Multi-agent + RAG + MCP | 2 | 0% | 60% | 368 | application_code_bug x1, downstream_dependency_latency x1 |

## Accuracy by traffic level

| Traffic | Config | n | Accuracy |
|---|---|---|---|
| high | 1. Single LLM + telemetry | 4 | 50% |
| low | 1. Single LLM + telemetry | 4 | 50% |
| medium | 1. Single LLM + telemetry | 4 | 75% |
| high | 2. Single LLM + RAG + MCP | 4 | 50% |
| low | 2. Single LLM + RAG + MCP | 4 | 50% |
| medium | 2. Single LLM + RAG + MCP | 4 | 50% |
| high | 3. Multi-agent + RAG + MCP | 4 | 50% |
| low | 3. Multi-agent + RAG + MCP | 4 | 50% |
| medium | 3. Multi-agent + RAG + MCP | 4 | 50% |

## Model comparison (multi-agent configuration)

| Model | n | Accuracy | Grounded evidence | FP rate | Mean latency (s) | Tokens / run |
|---|---|---|---|---|---|---|
| qwen2.5-1.5b-instruct | 6 | 50% | 83% | 100% | 168 | 12516 |
| qwen2.5-3b-instruct | 12 | 50% | 70% | 100% | 343 | 12831 |

Claude (Anthropic API) is implemented as an optional provider but was **not benchmarked**: no API key was available in the build environment.

## Standalone RAG retrieval benchmark

26 hand-labeled symptom queries against the runbook index (sentence-transformers/all-MiniLM-L6-v2, top-4).

| hit@1 | hit@3 | hit@k | primary doc @1 | MRR | mean latency (ms) |
|---|---|---|---|---|---|
| 92% | 100% | 100% | 85% | 0.96 | 17 |

Misses / partial hits:

- `connection refused to postgres port 5432, database health check failed OperationalError` -> retrieved ['RB-011', 'RB-001', 'RB-007', 'RB-002'], expected ['RB-001']
- `is a 2% rate of 404 and 422 responses normal background noise` -> retrieved ['RB-007', 'REF-002', 'RB-008', 'RB-010'], expected ['REF-002']

## Metric definitions

- **Root-cause accuracy**: predicted `root_cause_category` equals the category of the injected fault (`no_incident` for the healthy scenario).
- **False-positive rate**: healthy-scenario investigations that reported an incident.
- **Evidence grounded**: an evidence item's `quote` is found (normalised substring, or >=80% token overlap with every number present) in the tool outputs that configuration actually received. Ungrounded items are counted as unsupported claims.
- **Evidence relevant**: grounded evidence that mentions a signal of the injected fault (transparent regex list in `incidentlens/evaluation/scoring.py`).
- **Runbook retrieved / MRR**: the expected runbook for the scenario among the documents the configuration retrieved (configuration 1 has no retrieval).
- **MCP tool success**: tool calls that returned a result (`isError` false) / all tool calls. Configuration 1 reads telemetry directly and makes no MCP calls.
- **Latency**: wall-clock time of the whole investigation, including MCP calls and every LLM call.
