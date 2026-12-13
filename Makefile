# IncidentLens AI - common tasks. Run `make help`.
PY ?= .venv/bin/python
STREAMLIT ?= .venv/bin/streamlit

.PHONY: help install infra up down status seed index dashboard investigate test test-integration lint bench bench-quick report rag-bench screenshots clean-data

help:
	@grep -E '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  %-18s %s\n", $$1, $$2}'

install: ## create .venv and install the package with dev extras
	python3.11 -m venv .venv || uv venv -p 3.11 .venv
	$(PY) -m pip install -U pip && $(PY) -m pip install -e ".[dev]"

infra: ## start PostgreSQL + Prometheus (docker compose)
	docker compose up -d postgres prometheus

up: infra ## start infra, seed the database, start payment-gateway, shop-api, order-worker
	$(PY) -m incidentlens.environment.services up

down: ## stop the app services (infra keeps running)
	$(PY) -m incidentlens.environment.services down

status: ## show service status
	$(PY) -m incidentlens.environment.services status

seed: ## (re)seed the shop database with Faker data
	$(PY) -m incidentlens.shop.seed --reset

index: ## build the runbook vector index (ChromaDB)
	$(PY) -m incidentlens.rag.store build

dashboard: ## run the Streamlit dashboard on http://localhost:8501
	$(STREAMLIT) run incidentlens/dashboard/app.py

investigate: ## investigate the last 10 minutes with the multi-agent configuration
	$(PY) -m incidentlens.agents.investigator --minutes 10

test: ## unit tests (no services needed)
	$(PY) -m pytest -q -m "not integration and not llm"

test-integration: ## integration tests against the running stack (injects real faults)
	$(PY) -m pytest -q -m integration

lint: ## ruff
	$(PY) -m ruff check incidentlens tests scripts

rag-bench: ## standalone retrieval benchmark
	$(PY) -m incidentlens.evaluation.rag_benchmark

REPS ?= 2
bench: ## full benchmark: 6 scenarios x REPS (default 2) x 3 configs (~3.5 h on a 4-vCPU CPU-only machine)
	$(PY) -m incidentlens.evaluation.runner --reps $(REPS)

bench-quick: ## 1 rep of every scenario, multi-agent only
	$(PY) -m incidentlens.evaluation.runner --reps 1 --configs multi_agent --tag quick

report: ## aggregate results/runs/*.jsonl into CSV/JSON/charts/EVALUATION_REPORT.md and the README tables
	$(PY) -m incidentlens.evaluation.report --update-readme

screenshots: ## capture dashboard screenshots (dashboard must be running)
	$(PY) scripts/capture_screenshots.py
