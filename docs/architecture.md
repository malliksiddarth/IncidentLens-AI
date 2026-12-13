# Architecture

IncidentLens AI is a **locally tested, production-like prototype**: a small e-commerce platform that produces real
telemetry, a fault injector that breaks it in realistic ways, and a team of LLM agents that investigate the breakage
through a Model Context Protocol (MCP) server, grounded by a runbook knowledge base.

## System diagram

```mermaid
flowchart LR
    subgraph P["Sample platform - real processes"]
        direction TB
        TG["Traffic generator<br/>Poisson arrivals, Faker data"] -->|HTTP| API["shop-api<br/>FastAPI · SQLAlchemy pool 5+5"]
        API -->|SQL| PG[("PostgreSQL 16")]
        API -->|HTTP| PAY["payment-gateway<br/>(mock PSP)"]
        WK["order-worker"] -->|SQL poll| PG
    end

    TEL[("Genuine telemetry<br/>JSON logs · OpenTelemetry spans<br/>Prometheus metrics + alerts<br/>deployment history")]
    API --> TEL
    WK --> TEL
    HIST[("incident history<br/>SQLite")]

    MCP["MCP server · stdio · read-only<br/>get_application_logs · query_metrics<br/>get_service_health · get_database_status<br/>get_error_traces · get_deployment_history<br/>search_incident_history"]
    TEL --> MCP
    HIST --> MCP
    PG -. pg_stat_activity .-> MCP

    subgraph A["LangGraph agents (MCP client)"]
        direction TB
        LA["Log Analysis Agent"] --> RB["Runbook Agent"]
        MA["Metrics Analysis Agent"] --> RB
        RB --> RC["Root Cause Agent"]
    end
    MCP <-->|JSON-RPC| A
    KB[("Runbooks + reference docs<br/>ChromaDB · MiniLM")] -->|RAG + citations| RB
    LLM{{"Ollama qwen2.5-3b (default)<br/>Claude (optional)"}} --- A
    RC --> REP["InvestigationReport<br/>(Pydantic)"]
    REP -.-> HIST
    REP --> DASH["Streamlit dashboard"]
    REP --> EVAL["Evaluation harness<br/>MLflow · CSV/JSON · charts"]

    FI["Fault injector<br/>(operator only)"] -->|stop DB · leak connections · add latency · poison order · bad config| P
    FI --> GT[("ground-truth labels")]
    GT -. scoring only, after the investigation .-> EVAL
```

A static copy of this diagram is in `docs/architecture.png` (rendered from the same source).

## Components

| Component | Code | Notes |
|---|---|---|
| shop-api | `incidentlens/shop/app.py` | FastAPI, SQLAlchemy `QueuePool(5 + 5 overflow, 3 s timeout)`, Prometheus metrics, OpenTelemetry spans, structured JSON logs, hot-reloaded runtime config, background DB health monitor |
| payment-gateway | `incidentlens/shop/payment_gateway.py` | Stand-in for an external PSP; injected latency is the only chaos hook. Deliberately un-instrumented (you don't see inside a third party) |
| order-worker | `incidentlens/shop/worker.py` | Polls `orders` with `FOR UPDATE SKIP LOCKED`, reserves stock, builds a shipping label; heartbeat metric |
| Telemetry readers | `incidentlens/telemetry/readers.py` | Summarise raw telemetry into compact LLM-friendly structures (message templates with counts, span groups, baseline-vs-recent metric summaries with first-anomaly timestamps). Refuse to read the ground-truth directory |
| MCP server | `incidentlens/mcp_server/server.py` | Official MCP Python SDK (`MCPServer`), stdio transport, 7 tools, all annotated `readOnlyHint=True` |
| MCP client | `incidentlens/agents/mcp_client.py` | `mcp.Client` over stdio; timeouts, bounded retries for transport errors (never for tool errors), call history; converts MCP tool schemas into function-calling specs for the LLM |
| RAG | `incidentlens/rag/store.py`, `knowledge_base/` | 12 runbooks + 6 reference notes written for this architecture; section-aware chunking with overlap; ChromaDB (cosine) + `all-MiniLM-L6-v2`; metadata filters on component / doc type with unfiltered fallback; per-document diversity; citations `[RB-002] Title § Section (path)` |
| Agents | `incidentlens/agents/graph.py` | LangGraph `StateGraph`: Log and Metrics agents run in parallel, join into the Runbook agent, then the Root Cause agent |
| Baselines | `incidentlens/agents/baselines.py` | Config 1 (single LLM over a direct telemetry snapshot) and config 2 (single LLM with MCP + RAG) |
| LLM layer | `incidentlens/agents/llm.py` | Ollama (default) and Anthropic providers behind one interface; JSON-schema structured output, validation, one repair attempt, timeouts, retries, token/cost accounting |
| Fault injection | `incidentlens/environment/faults.py` | Six scenarios, recovery to baseline, ground truth written to `data/ground_truth` |
| Evaluation | `incidentlens/evaluation/` | Runner (episodes, MLflow), scoring (accuracy, grounding, relevance, retrieval, tool reliability), report (CSV/JSON/PNG/Markdown), RAG benchmark |
| Dashboard | `incidentlens/dashboard/` | Streamlit + Plotly only |

## The investigation flow (multi-agent configuration)

1. **Log Analysis Agent**: makes two deterministic MCP calls (`get_application_logs` for WARNING and above, and `get_error_traces`), then
   one **LLM tool-selection turn** where the model can call up to two more tools (e.g. a narrower log search,
   deployment history) or reply `DONE`. It then writes structured `LogFindings`.
2. **Metrics Analysis Agent** (in parallel): `query_metrics(overview)`, `get_service_health` and `get_database_status`, then the same
   tool-selection turn (e.g. `query_metrics` for one metric at finer resolution), then `MetricFindings`.
3. **Runbook Agent**: turns both findings into 1–2 search queries plus component filters (`RunbookQueryPlan`),
   and always adds one more query made of the verbatim log patterns the Log agent observed. Rankings from all
   queries are fused with reciprocal-rank fusion; at most 5 chunks (2 per document) are kept, and the numbered
   `## Remediation` steps of matching runbooks are extracted.
4. **Root Cause Agent**: adds `get_deployment_history` and `search_incident_history`, then writes the final
   `InvestigationReport`: category, summary, confidence, up to 5 evidence items with verbatim quotes, alternative
   hypotheses, remediation steps (risk level, whether approval is required, runbook citation), uncertainty and a timeline.

**Graceful degradation.** Every LLM step is wrapped: if the model times out, fails or keeps producing invalid JSON,
the agent falls back to a deterministic summary of the raw tool data (`degraded_agents` records which), and the
graph continues. A degraded root-cause step produces an `unknown` report with confidence 0 that still carries the
deterministic evidence. Tool failures are returned to the LLM as data (`ok=false`), never raised.

## Ground-truth isolation

* Labels exist only in `data/ground_truth/` (written by the fault injector, read by the evaluation harness).
* `telemetry/readers.py::_assert_safe` refuses any read under that directory; the MCP server uses only those readers.
* The chaos endpoints (`/internal/chaos`, the gateway's `/__admin/*`) require a token and are excluded from logs,
  metrics and traces, so the agents see a fault's *effects*, never the switch that caused it.
* The MCP server subprocess gets a filtered environment (`IL_*`, `PATH`, `HOME`, `PYTHON*`, `LANG*`).
* `tests/test_isolation.py` statically checks that nothing under `agents/`, `mcp_server/`, `rag/`, `telemetry/` or
  `storage/` imports the environment or evaluation packages or mentions the label files.
* Benchmark investigations use an **empty, per-run incident-history database** and are not saved to it, so one
  configuration cannot find another configuration's conclusion about the same incident.

## The six scenarios

| Scenario | What is actually done | Expected category |
|---|---|---|
| healthy | nothing (sometimes a harmless config deploy) | `no_incident` |
| db_outage | `docker stop` of the PostgreSQL container | `database_unavailable` |
| db_pool_exhaustion | enables a legacy stock-check code path that leaks a pooled connection per checkout (left *idle in transaction*) | `database_connection_pool_exhaustion` |
| high_latency | payment gateway adds 1.8–3.2 s (±0.5 s jitter) per authorization | `downstream_dependency_latency` |
| worker_failure | inserts a partner-import order whose address uses `zip` instead of `postal_code`; the worker crashes with `KeyError` | `background_worker_failure` |
| invalid_config | deploys runtime config with `pricing.tax_rate` = `"8%"`, `"eight_percent"` or `"0,08"`; checkout raises `ValueError` | `configuration_error` |

## Why these choices

* **qwen2.5-3b-instruct (Q4_K_M) as the default model**: the machine has 4 vCPU, 15 GB RAM and no GPU. On a
  2k-token prompt with a JSON schema it took 38 s and produced accurate evidence. qwen2.5-1.5b took 15 s but
  invented a "pool exhausted" quote. qwen3-4b took 88 s. The 1.5b model is kept for the model-comparison benchmark.
* **Ollama in Docker, models imported from GGUF**: the Ollama registry was not reachable from the build machine,
  so the official GGUF files were downloaded from Hugging Face and registered with `ollama create`
  (`scripts/setup_models.sh --gguf`). With normal internet access `scripts/setup_models.sh` simply pulls them.
* **Bounded strings in every schema** (`maxLength`, enforced by Ollama's grammar): without them the 3B model fell
  into repetition loops inside a quoted string and hit the token limit (seen in the first end-to-end run).
* **Services on the host, infrastructure in Docker**: the fault injector must be able to stop, start and crash
  processes and containers. The dashboard and services are Python processes managed by `environment/services.py`.
