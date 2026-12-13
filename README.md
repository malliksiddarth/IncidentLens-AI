# IncidentLens AI: multi-agent production incident investigator

IncidentLens AI investigates production incidents the way an on-call engineer's first 30 minutes should go:
read the logs and traces, check the metrics and the database, look at recent deployments, find the right runbook,
and write down the most likely root cause, the evidence for it, what else it could be, and what to do safely.

Four **LangGraph** agents do this against **real telemetry** from a small e-commerce platform, through a
**read-only Model Context Protocol (MCP) server**, grounded by a **RAG** index of runbooks, using a **free local
LLM** (Ollama, `qwen2.5-3b-instruct`; Claude is optional). Six kinds of real failure are injected into the
platform, and three architectures are **benchmarked** against the hidden ground truth.

> **Status:** a locally tested, production-like prototype, **not** a deployed enterprise production system.
> Everything below was run on one 4 vCPU / 15 GB RAM machine without a GPU. The results tables in this README are
> generated from `results/`, which the evaluation harness produced. **Headline:** the pipeline runs reliably end to
> end (0 failed runs, 100% MCP tool success), but with a free 3B model the root-cause accuracy is about 50–60% and
> healthy traffic is always reported as an incident. See [Evaluation results](#evaluation-results) and
> [Limitations](#limitations).

![Architecture](docs/architecture.png)

---

## Contents

- [The business problem](#the-business-problem)
- [What it does](#what-it-does)
- [Architecture](#architecture)
- [AI components](#ai-components)
- [Quick start](#quick-start)
- [Using it](#using-it)
- [Evaluation results](#evaluation-results)
- [Testing](#testing)
- [Limitations](#limitations)
- [Repository layout](#repository-layout)

## The business problem

When checkout starts failing, the first half hour of an incident is spent correlating signals that live in
different tools: an error spike in one dashboard, `QueuePool limit … reached` in the logs, a connection count in
`pg_stat_activity`, a config change someone shipped twenty minutes earlier, and a runbook nobody remembers.
Mean time to resolution is dominated by that diagnosis step, not by the fix. Automating the first pass gives
the on-call engineer a structured hypothesis with evidence, cited procedures and explicit uncertainty within
minutes. That shortens diagnosis and makes hand-offs better, as long as the system is honest about what it does
not know.

## What it does

* **A real platform to break.** `shop-api` (FastAPI + PostgreSQL connection pool), a mock payment gateway, and a
  background `order-worker`, with Faker-seeded data, a Poisson traffic generator, structured JSON logs,
  OpenTelemetry traces and Prometheus metrics with alert rules.
* **Six fault scenarios that change the running system**, with automatic recovery:

  | Scenario | What is actually done | Ground-truth category |
  |---|---|---|
  | healthy | nothing (optionally a harmless config deploy) | `no_incident` |
  | db_outage | `docker stop` the PostgreSQL container | `database_unavailable` |
  | db_pool_exhaustion | a legacy code path leaks a pooled connection per checkout (*idle in transaction*) | `database_connection_pool_exhaustion` |
  | high_latency | the payment gateway answers 1.8–3.2 s slower | `downstream_dependency_latency` |
  | worker_failure | a malformed partner order (`zip` instead of `postal_code`) crashes the worker | `background_worker_failure` |
  | invalid_config | a config deploy sets `tax_rate` to `"8%"` / `"eight_percent"` / `"0,08"` | `configuration_error` |

  The agents never see these labels (see [ground-truth isolation](docs/architecture.md#ground-truth-isolation)).
* **An AI investigation** that produces a validated `InvestigationReport`: incident yes/no, severity, root-cause
  category and summary, confidence, up to five evidence items with **verbatim quotes**, alternative hypotheses,
  remediation steps with risk, an approval flag and a runbook citation, uncertainty, and a timeline.
* **A Streamlit dashboard** (Streamlit + Plotly only) to watch the platform, inject faults, run and follow
  investigations, search logs, review history and read the benchmark.
* **An evaluation harness** (pytest + MLflow) that replays scenarios under varying traffic and compares three
  architectures on accuracy, false positives, evidence grounding, retrieval, tool reliability, latency and tokens.

## Architecture

```
traffic ─▶ shop-api ─▶ PostgreSQL          fault injector ─▶ (DB / pool / gateway / worker / config)
              │  └────▶ payment-gateway               └──▶ ground-truth labels (scoring only)
order-worker ─┘
   │  JSON logs · OTel spans · Prometheus · deployments · pg_stat_activity
   ▼
MCP server (stdio, 7 read-only tools) ◀──JSON-RPC──▶ LangGraph agents ◀── runbook RAG (ChromaDB)
                                                    Log ∥ Metrics → Runbook → Root Cause
                                                                         │
                                         InvestigationReport ─▶ dashboard · incident history · evaluation
```

Details, design decisions and the isolation guarantees are in **[docs/architecture.md](docs/architecture.md)**.

## AI components

| Capability | Implementation |
|---|---|
| Multi-agent orchestration | LangGraph `StateGraph`: Log Analysis ∥ Metrics Analysis → Runbook → Root Cause. Shared typed state; each node degrades to a deterministic fallback on LLM failure (`incidentlens/agents/graph.py`) |
| LLM integration | One interface for **Ollama** (default, free, local) and **Claude** (optional: `IL_LLM_PROVIDER=anthropic`, `claude-opus-5-5`, structured outputs, server-side refusal fallback). JSON-schema-constrained output → Pydantic validation → one repair attempt; timeouts, retries, token and cost accounting (`agents/llm.py`) |
| MCP | Official MCP Python SDK. Server: `MCPServer` over stdio with 7 tools annotated `readOnlyHint` (`mcp_server/server.py`). Client: `mcp.Client` subprocess session, tool discovery, schema conversion for function calling, timeouts, retries, call audit log (`agents/mcp_client.py`) |
| Tool calling | Each specialist (and the single-agent baseline) gets one turn in which the LLM chooses up to two follow-up MCP calls from the discovered tool schemas, or replies DONE |
| RAG | 12 runbooks + 6 reference notes written for this system. Section-aware chunking with overlap, `all-MiniLM-L6-v2` embeddings, ChromaDB cosine index, metadata filters (component, doc type) with fallback, per-document diversity, citations `[RB-002] Title § Section (path)` (`rag/store.py`, `knowledge_base/`) |
| Observability | OpenTelemetry tracing (FastAPI, SQLAlchemy, httpx auto-instrumentation + manual spans) exported as JSONL (OTLP optional), structured JSON logs with trace ids, Prometheus metrics and alert rules |
| Automated RCA | Root Cause agent combines findings, deployment history, similar past incidents and runbook procedures into the final report |
| Evaluation | Episodes of reset → baseline → inject → traffic → investigate with all configurations on the same window → score → reset. MLflow tracking, JSON/CSV/PNG/Markdown outputs, standalone RAG benchmark (`incidentlens/evaluation/`) |

## Quick start

Prerequisites: Linux or macOS, Python 3.11, Docker with Compose, ~8 GB free RAM, ~5 GB disk for models.

```bash
git clone <this repo> incidentlens-ai && cd incidentlens-ai
make install                          # .venv + pip install -e ".[dev]"
cp .env.example .env                  # defaults work as-is
make infra                            # PostgreSQL 16 + Prometheus 3.5 (docker compose)
```

Local LLM (free). Use the native Ollama app, or run it in Docker:

```bash
docker compose --profile ollama up -d ollama     # skip if you run Ollama natively
scripts/setup_models.sh                          # pulls qwen2.5 3B + 1.5B and names them as the code expects
```

If the Ollama registry is unreachable, download the official GGUF files from Hugging Face
(`Qwen/Qwen2.5-3B-Instruct-GGUF`, file `qwen2.5-3b-instruct-q4_k_m.gguf`) and run
`scripts/setup_models.sh --gguf <dir>`. That is how the build machine was set up.

Start the platform, build the index, open the dashboard:

```bash
make up                               # seeds the DB, starts payment-gateway, shop-api, order-worker
make index                            # builds the ChromaDB runbook index (downloads the embedding model once)
make dashboard                        # http://localhost:8501
```

Optional Claude provider: set `ANTHROPIC_API_KEY` (or sign in with `ant auth login`), then set
`IL_LLM_PROVIDER=anthropic`, or choose "anthropic" on the simulator page.

## Using it

**Dashboard (http://localhost:8501).** On *Incident Simulator*, pick a scenario, click *Inject fault*, then
*Start traffic*, wait a minute, then click *Start investigation*. Follow the agents live on *AI Investigation*, and click
*Reset environment* when done. *Overview*, *Live Logs* and *Incident History* work at any time. *Evaluation*
shows the benchmark.

**CLI:**

```bash
python -m incidentlens.environment.faults inject worker_failure      # break something
python -m incidentlens.environment.traffic --rps 5 --duration 90     # drive traffic
python -m incidentlens.agents.investigator --minutes 5               # investigate (multi-agent)
python -m incidentlens.agents.investigator --minutes 5 --config single_llm_rag_mcp
python -m incidentlens.environment.faults reset                      # recover
python -m incidentlens.mcp_server                                    # the MCP server alone (stdio), for any MCP client
```

Screenshots of every page are in [docs/screenshots](docs/screenshots), captured from the running system with a
pool-exhaustion fault injected. The investigation shown was started from the Simulator page against that fault and
named it correctly in 381 s. That is one run, shown to illustrate the interface, not as evidence. Real
investigation reports from the benchmark, correct and incorrect, are in [docs/example_reports](docs/example_reports).

| Overview (live fault) | AI investigation |
|---|---|
| ![Overview](docs/screenshots/01-overview.png) | ![AI investigation](docs/screenshots/03-ai-investigation.png) |
| **Live logs** | **Evaluation** |
| ![Live logs](docs/screenshots/04-live-logs.png) | ![Evaluation](docs/screenshots/06-evaluation.png) |

## Evaluation results

**What was run.** 6 scenarios × 2 repetitions × 3 configurations = 36 investigations with `qwen2.5-3b-instruct` on
CPU, each configuration on the same incident window, plus a smaller model comparison (`qwen2.5-1.5b-instruct`,
multi-agent only). Method, metric definitions and threats to validity: [docs/evaluation_methodology.md](docs/evaluation_methodology.md).
Full tables, per-traffic results and charts: [results/EVALUATION_REPORT.md](results/EVALUATION_REPORT.md).
Every number can be traced to a raw investigation record.

> **Live vs historical vs illustrative.** The dashboard's *Overview* and *Live Logs* pages, and an investigation
> while it runs, show **live** measurements of the running system (badge *LIVE MEASUREMENT*). Past investigations
> reopened from history are marked *STORED RESULT*. This section, `results/` and the *Evaluation* page show
> **historical benchmark results** from the run described here (badge *HISTORICAL BENCHMARK*). The screenshots and the example reports in
> `docs/` are real outputs captured at one point in time, chosen to **illustrate** the system; they are not
> additional evidence.

<!-- results:start -->
_Generated by `python -m incidentlens.evaluation.report --update-readme` from main-20261212T181357Z.jsonl, model-1.5b-20261212T210706Z.jsonl. Main tables: 36 investigations with qwen2.5-3b-instruct on CPU; the model comparison adds 6 with other models. Historical benchmark results, not a live measurement._

| Metric | 1. Single LLM + telemetry | 2. Single LLM + RAG + MCP | 3. Multi-agent + RAG + MCP |
|---|---|---|---|
| Investigations | 12 | 12 | 12 |
| Root-cause accuracy (95% CI) | 58% (32%–81%) | 50% (25%–75%) | 50% (25%–75%) |
| Fault detected (fault scenarios) | 100% | 100% | 100% |
| False positives (healthy scenario) | 100% of 2 | 100% of 2 | 100% of 2 |
| Evidence quotes found in tool output | 82% | 79% | 70% |
| Unsupported evidence claims / run | 0.75 | 0.92 | 1.42 |
| Evidence relevant to the injected fault | 29% | 37% | 32% |
| Expected runbook retrieved | n/a | 83% | 75% |
| MCP tool-call success | n/a | 100% | 100% |
| Latency mean / p95 (s) | 136 / 234 | 200 / 245 | 343 / 407 |
| LLM calls / run | 1.0 | 2.0 | 6.0 |
| Tokens / run | 3652 | 9699 | 12831 |
| Degraded / failed runs | 0 / 0 | 0 / 0 | 0 / 0 |
| API cost | $0.00 | $0.00 | $0.00 |

Root-cause accuracy by scenario (correct / investigations):

| Scenario | 1. Single LLM + telemetry | 2. Single LLM + RAG + MCP | 3. Multi-agent + RAG + MCP |
|---|---|---|---|
| db_outage | 1 / 2 | 0 / 2 | 2 / 2 |
| db_pool_exhaustion | 2 / 2 | 2 / 2 | 2 / 2 |
| healthy | 0 / 2 | 0 / 2 | 0 / 2 |
| high_latency | 2 / 2 | 2 / 2 | 2 / 2 |
| invalid_config | 0 / 2 | 0 / 2 | 0 / 2 |
| worker_failure | 2 / 2 | 2 / 2 | 0 / 2 |

Model comparison, multi-agent configuration, same scenarios:

| Model | n | Accuracy | Evidence grounded | Latency mean (s) | Tokens / run |
|---|---|---|---|---|---|
| qwen2.5-1.5b-instruct | 6 | 50% | 83% | 168 | 12516 |
| qwen2.5-3b-instruct | 12 | 50% | 70% | 343 | 12831 |

Standalone retrieval benchmark (26 labelled queries, all-MiniLM-L6-v2): hit@1 92%, hit@3 100%, MRR 0.96, 17 ms per query.
<!-- results:end -->

![Quality by configuration](results/charts/quality_by_config.png)

**What the numbers say** (36 investigations, so read every difference of one or two runs as noise):

* **No architecture wins on accuracy with a 3B model.** Root-cause accuracy is 7/12, 6/12 and 6/12, with 95%
  intervals that overlap almost completely. The multi-agent pipeline costs about 2.5× the latency and 3.5× the
  tokens of the single call. On this hardware and model, that cost bought no measurable accuracy.
* **Every configuration reports an incident every time.** All 6 healthy-scenario investigations (2 per
  configuration) reported `downstream_dependency_latency` from normal data, so the 100% fault-detection rate tells
  you nothing on its own. The same bias makes `high_latency` look easy (6/6). The trigger is that the "slowest
  traces" and gateway-latency lines are read without an absolute reference: payment is 89% of a 94 ms checkout,
  which is normal.
* **Where the configurations differ, the evidence goes both ways.** The multi-agent pipeline was the only one to
  separate `db_outage` from pool exhaustion in both runs: its Metrics agent's findings state "Connection refused"
  explicitly, while the single call read the same `get_database_status` output and still said pool exhaustion.
  It also missed `worker_failure` in both runs (once `application_code_bug`, which
  overlaps the category definition, once latency).
* **Having the deployment record was not enough.** All 6 `invalid_config` investigations were wrong, including the 4
  that saw a `pricing.tax_rate` deploy 0–7 seconds before the first `ValueError: could not convert string to float`.
  The model did not connect the two.
* **Grounding is decent, not perfect.** 70–82% of evidence quotes were found in the tool output the configuration
  received. Most unsupported quotes are stitched from two records (a log message with a trace's duration). The
  multi-agent pipeline produces the most (1.4 per run), plausibly because findings pass through more LLM hops.
* **Self-reported confidence is uninformative.** Mean confidence is about 0.8 whether the answer is right or wrong.
* **The engineering held up.** 0 failed and 0 degraded runs out of 36 (after bounding every string field), 100%
  MCP tool-call success, and the expected runbook retrieved in 83% (single LLM) and 75% (multi-agent) of
  investigations. The optional LLM-chosen tool calls were almost never used: the 3B model replies `DONE`.

**Model size (1.5B vs 3B, multi-agent).** The 1.5B model ran one repetition per scenario (n=6), against two for the 3B
model (n=12). It got 3 of 6 right in about half the time (168 s vs 343 s mean). That is not evidence that the smaller
model is as good. It answered `database_connection_pool_exhaustion` in 4 of 6 investigations, including healthy,
`high_latency` and `invalid_config`, so its correct pool answer says little. On the same first repetition the 3B model
also scored 3 of 6, but on a different set: both got `db_outage` and pool exhaustion right, only the 1.5B model got
`worker_failure`, and only the 3B model got `high_latency`. The higher grounding rate (83% vs 70%) comes from six runs
and is within noise ([chart](results/charts/model_comparison.png)).

**What would likely help** (hypotheses, not measured here): a stronger model (the Claude provider is implemented
but untested for lack of a key); putting SLO thresholds and deterministic change-correlation ("deploy X at T-70s,
first error at T-70s") into the tool outputs; and an explicit "is anything abnormal?" step before diagnosis.

## Testing

```bash
make test               # unit tests: no services, no model (~10 s)
make test-integration   # against the running stack; injects and recovers real faults
make lint
```

The unit tests cover schemas and bounded outputs, the LLM layer (repair, truncation, Claude request shape and
refusal handling with a fake client), a **real MCP stdio session** (tool discovery, read-only annotations,
round-trips, unknown-tool rejection), the LangGraph pipeline with a scripted LLM (happy path, LLM-chosen tool
calls, full degradation), telemetry readers, the knowledge base, scoring, a render of every dashboard page with no
services and no data (Streamlit `AppTest`), and a static **ground-truth isolation** check: 118 tests, about 10 s. CI (`.github/workflows/ci.yml`) runs lint and the unit tests.

## Limitations

* **A prototype, tested locally.** The platform, PostgreSQL, Prometheus, Ollama and the agents all run on one
  machine. Nothing has been deployed or load-tested beyond the traffic generator's ~9 requests/s.
* **It over-diagnoses.** With `qwen2.5-3b-instruct`, every configuration reported an incident on healthy traffic
  (6 of 6) and missed every invalid-config fault (6 of 6), even with the deployment record in view. Do not use the
  current verdicts without a human reading the evidence.
* **Slow on CPU.** At about 8–9 generated tokens/s, a multi-agent investigation takes 4–7 minutes (mean 343 s).
  That is fine for a second opinion on a running incident and too slow for paging-time triage. GPU or
  hosted-model latency was not measured.
* **A small model.** The 3B model produces valid JSON reliably only because every string field is bounded and the
  prompts are short. Reports still contain mistakes a person would not make. Some quotes are stitched from two records.
  In 14 of 30 fault investigations at least one remediation step cites a runbook other than the one for the
  injected failure (e.g. the pool-exhaustion runbook for a database outage the same report diagnosed correctly).
  Some timeline entries are malformed. Self-reported confidence (about 0.8) is the same whether the answer is right
  or wrong.
* **Small evaluation.** 36 investigations, 2 per scenario and configuration, plus 6 for the 1.5B model. The 95%
  intervals are wide; differences of one or two runs are noise.
* **Six fault types, designed together with the runbooks.** Real incidents have more causes, partial failures and
  several things wrong at once. The knowledge base was written for this platform, so retrieval is easier than in a
  real wiki. Two category pairs overlap (worker crash vs code bug, config error vs code bug), and only the scenario's
  designated category counts as correct.
* **Grounding and relevance are checked lexically.** A quote that exists in the data can still be misread, and the
  relevance regexes can be fooled. No human or LLM judge rated the explanations. Two scorer fixes were made during
  the run and every run was re-scored ([methodology](docs/evaluation_methodology.md#isolation-and-fairness)).
* **Claude was not benchmarked.** The Anthropic provider (structured outputs, refusal fallback, token accounting)
  is unit-tested against a fake client only; no API key was available.
* **Models were imported from GGUF.** The Ollama registry was unreachable from the build machine, so the official
  Qwen GGUF files from Hugging Face were imported (`scripts/setup_models.sh --gguf`). Registry builds use the same
  quantisation but were not compared.
* **Simplified telemetry backends.** Logs and traces are JSONL files read by the MCP server rather than
  Loki/Tempo, and the deployment log is a file. The MCP tool interface is the part that would stay the same in front
  of real backends.

## Repository layout

```
incidentlens/        shop · telemetry · environment · mcp_server · agents · rag · storage · evaluation · dashboard
knowledge_base/      runbooks (RB-001…012) and reference notes (REF-001…006)
tests/               unit tests, tests/integration (live stack)
results/             benchmark outputs: CSV, JSON, charts, EVALUATION_REPORT.md
docs/                architecture, evaluation methodology, interview guide, screenshots, example reports
docker/, docker-compose.yml, Makefile, scripts/
```

Further reading: [evaluation methodology](docs/evaluation_methodology.md) ·
[technical walkthrough / interview guide](docs/interview_guide.md) · [CLAUDE.md](CLAUDE.md) (contributor rules).

## License

MIT. See [LICENSE](LICENSE). Runbooks and reference notes were written for this project. Links to official
PostgreSQL, SQLAlchemy, Prometheus and OpenTelemetry documentation are references only; no third-party text is reproduced.
