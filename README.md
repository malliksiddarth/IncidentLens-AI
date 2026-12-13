# IncidentLens AI

An AI-powered incident investigation system using LangGraph, MCP, RAG, OpenTelemetry, Prometheus and local LLMs for root cause analysis and resolution recommendations.

The idea behind this project is to reduce the manual work involved in investigating application failures. Instead of going through logs, metrics, traces, deployment history and troubleshooting documents separately, the system brings these signals together and generates a structured investigation report with supporting evidence.

This is a locally tested, AI-assisted engineering prototype, not a deployed production system.

## Architecture

![IncidentLens AI architecture](docs/architecture.png)

The project uses a lightweight e-commerce backend as a test environment. The backend is instrumented to generate actual telemetry while traffic and controlled failures are introduced. The e-commerce application is not the main product.

The investigation workflow has four agents:

| Agent | Responsibility |
| --- | --- |
| Log Analysis | Analyzes application logs, exceptions and traces. |
| Metrics Analysis | Checks Prometheus metrics, service health and database status. |
| Runbook | Retrieves relevant troubleshooting procedures from ChromaDB. |
| Root Cause | Combines the findings, deployment history and past incidents into a structured report. |

LangGraph runs the log and metrics agents in parallel before the runbook and root cause stages. A read-only MCP server exposes seven telemetry and diagnostic tools. Pydantic validates the final investigation report, which includes severity, root cause, evidence, alternative hypotheses, confidence and recommended resolution steps. Recommendations are not executed automatically.

## Tech stack

| Component | Tools |
| --- | --- |
| Agent orchestration | LangGraph, Python, Pydantic |
| LLM | Ollama, Qwen2.5 3B / 1.5B; optional Anthropic integration (not live-tested) |
| Tool integration | Model Context Protocol (MCP), stdio JSON-RPC |
| RAG | ChromaDB, Sentence Transformers, all-MiniLM-L6-v2 |
| Observability | OpenTelemetry, Prometheus, structured JSON logs and traces |
| Test environment | FastAPI, PostgreSQL, SQLAlchemy, Faker, Docker Compose |
| Dashboard | Streamlit, Plotly |
| Evaluation and testing | MLflow, pytest, Ruff |

## Incident simulation

Five failure scenarios and one healthy control are used to evaluate the system.

| Scenario | What happens |
| --- | --- |
| Database outage | PostgreSQL becomes unavailable. |
| Connection pool exhaustion | A connection leak exhausts the SQLAlchemy pool. |
| High latency | The mock payment gateway responds slowly. |
| Worker failure | A malformed order causes the background worker to fail. |
| Invalid configuration | A configuration change introduces an invalid tax rate. |
| Healthy | Normal traffic without an injected failure. |

The simulator records the expected root cause separately from the agent workflow. These labels are used for evaluation, not as input to the investigation.

## Dashboard

The Streamlit application includes six pages: Overview, Incident Simulator, AI Investigation, Live Logs, Incident History and Evaluation.

| Overview | Incident Simulator |
| --- | --- |
| ![Overview](docs/screenshots/01-overview.png) | ![Simulator](docs/screenshots/02-incident-simulator.png) |
| **AI Investigation** | **Live Logs** |
| ![Investigation](docs/screenshots/03-ai-investigation.png) | ![Logs](docs/screenshots/04-live-logs.png) |
| **Incident History** | **Evaluation** |
| ![History](docs/screenshots/05-incident-history.png) | ![Evaluation](docs/screenshots/06-evaluation.png) |

## Evaluation and results

One of the main objectives was to understand whether adding RAG, MCP and multiple agents actually improves incident diagnosis compared to a single LLM.

The initial benchmark consists of 36 investigations: six scenarios, two repetitions and three configurations. All three configurations use Qwen2.5 3B Instruct on a CPU-only machine (4 vCPUs, 15 GB RAM).

| Metric | Single LLM + telemetry | Single LLM + RAG + MCP | Multi-agent + RAG + MCP |
| --- | ---: | ---: | ---: |
| Root cause accuracy | 7/12 (58.3%) | 6/12 (50%) | 6/12 (50%) |
| Evidence grounding | 82% | 79% | 70% |
| Healthy false positives | 2/2 | 2/2 | 2/2 |
| MCP tool success | N/A | 100% | 100% |
| Average latency | 136 s | 200 s | 343 s |
| Average tokens | 3,652 | 9,699 | 12,831 |
| Failed investigations | 0/12 | 0/12 | 0/12 |

![Benchmark comparison](results/charts/quality_by_config.png)

The standalone RAG benchmark uses 26 labeled queries against 12 runbooks and six reference documents. It achieved 92% hit@1, 100% hit@3 and 0.96 MRR, with an average warm query latency of 17 ms. These results measure retrieval on this project's knowledge base, not end-to-end diagnostic accuracy.

### Findings

The multi-agent workflow did not improve overall accuracy in this initial experiment. It correctly identified both database outages, but missed both worker failures. It also required approximately 2.5 times the average latency of the single-LLM baseline.

All three configurations incorrectly detected incidents during healthy traffic and failed to identify the invalid configuration scenario. The results suggest that adding more agents alone is not enough. The system needs better anomaly thresholds, deployment-to-error correlation and stronger evidence validation.

A separate six-investigation experiment with Qwen2.5 1.5B achieved 50% accuracy at an average latency of 168 seconds. The sample sizes are too small to establish which model or architecture is better.

The benchmark is an initial baseline, not a production performance claim. Evidence grounding is measured through lexical matching, not human verification of causal reasoning. The local models incurred no API charges; hardware and electricity costs are excluded.

Full results: [Evaluation report](results/EVALUATION_REPORT.md) | [Evaluation methodology](docs/evaluation_methodology.md) | [Example investigations](docs/example_reports)

## Running locally

Prerequisites: Python 3.11, Docker Compose, Ollama and approximately 8 GB of available RAM.

```bash
git clone https://github.com/malliksiddarth/IncidentLens-AI.git
cd IncidentLens-AI
make install
```

**Current setup limitation:** the repository is missing the `docker/prometheus/prometheus.yml` and `docker/prometheus/alert_rules.yml` files required by Docker Compose. Restore these configuration files before starting the complete stack. The following commands describe the intended local workflow once those files are available.

```bash
make infra
# Start native Ollama first, or use the optional Docker profile:
# docker compose --profile ollama up -d ollama
bash scripts/setup_models.sh
make up
make index
make dashboard
```

Open `http://localhost:8501`. Select a scenario in Incident Simulator, inject the fault, start traffic and then start an investigation. Reset the environment after testing.

Run tests and evaluation using:

```bash
make test
make lint
make test-integration  # requires the running stack
make rag-bench
make bench
make report
```

The original local build reported 118 unit tests and four integration tests passing. These have not been independently rerun from the published repository. GitHub Actions CI is not currently included.

## Repository structure

```text
incidentlens/       # Agents, MCP, RAG, telemetry, dashboard and test application
knowledge_base/     # Runbooks and reference documents
results/            # Benchmark records, reports and charts
docs/               # Architecture, methodology, screenshots and example reports
scripts/            # Local setup and utility scripts
tests/              # Unit and integration tests
Makefile
docker-compose.yml
pyproject.toml
requirements.txt
LICENSE
```

## Next steps

- Add a deterministic health check before triggering root cause analysis.
- Correlate configuration changes with the first occurrence of errors.
- Validate evidence against individual telemetry records before generating recommendations.
- Compare stronger models and expand the benchmark with more repetitions and unseen failures.
- Restore missing infrastructure configuration and add CI for reproducible testing.

## License

Released under the [MIT License](LICENSE). Third-party libraries and models remain subject to their respective licenses.
