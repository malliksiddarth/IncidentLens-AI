# Evaluation methodology

The benchmark answers one question: **given only a time window and read access to telemetry, does each configuration
find the root cause of a real, injected failure, and are its claims supported by data it actually saw?**

## Configurations compared

| # | Configuration | What the LLM gets | LLM calls |
|---|---|---|---|
| 1 | Single LLM + telemetry | One prompt with a fixed snapshot read directly from the telemetry readers (log pattern summary, metric overview, trace summary). No MCP, no RAG, no tool choice. | 1 |
| 2 | Single LLM + RAG + MCP | Six MCP calls plus a history search, runbook retrieval driven by the observed error patterns, **one tool-selection turn** over all 7 tools, then one report. | 2 |
| 3 | Multi-agent + RAG + MCP | The LangGraph pipeline (Log ∥ Metrics → Runbook → Root Cause), each specialist with its own tool-selection turn. | 6 |

Configuration 1 deliberately sees only the three classic signals (logs, metrics, traces). It has no database status,
service health or deployment history, because those come through MCP tools. A difference between 1 and 2 therefore
reflects tool access plus retrieval together. A difference between 2 and 3 reflects the agent decomposition, since
both see the same tools and knowledge base.

All three use the same model (`qwen2.5-3b-instruct`, Q4_K_M, temperature 0.1, 8k context), the same report schema
and the same category list. A separate run compares `qwen2.5-1.5b-instruct` on configuration 3.

## Episodes

For each scenario and repetition the harness (`incidentlens/evaluation/runner.py`):

1. resets the environment to a healthy baseline (DB up, chaos hooks off, config rolled back, poison orders quarantined, worker restarted);
2. drives **45 s of settle traffic** (not investigated; it lets services and Prometheus `rate()[1m]` windows settle after the reset);
3. **window start**; 50 s of baseline traffic;
4. on odd repetitions, ships a **harmless configuration deployment** 2 s before the fault (a realistic red herring);
5. injects the fault and drives **70 s of traffic under the fault**; **window end**;
6. runs every configuration, one after another, on the **same window** while the fault is still active (so live
   tools such as `get_database_status` show the same state to every configuration);
7. scores each investigation against the label, then resets.

Traffic level rotates per repetition (`low` 2 rps, `medium` 5 rps, `high` 9 rps, offset per scenario), and fault
parameters (tax-rate typo, latency amount, poison-order contents) are seeded per episode. Investigations receive a
generic trigger ("On-call engineer requested an investigation of the shop platform for this time window.") and are
not told whether anything is wrong. The healthy scenario measures false positives.

## Metrics

| Metric | Definition |
|---|---|
| Root-cause accuracy | `root_cause_category` equals the scenario's category (`no_incident` for healthy). 95% Wilson interval reported. |
| Fault detection rate | Fault scenarios where `incident_detected` is true and the category is not `no_incident`. |
| False-positive rate | Healthy-scenario investigations that reported an incident. |
| Evidence grounded | An evidence item counts as grounded if its quote appears in the tool outputs that configuration actually received: either as a normalised substring, or with at least 80% of its words **and** every number in it inside **one single** tool output. Requiring one output rejects quotes stitched together from different records (e.g. a log message with a trace's duration and another entry's timestamp), which small models produce often. Telemetry evidence is checked against telemetry tool outputs only; runbook text counts only for evidence whose source is `runbook`. |
| Unsupported claims | Evidence items that are not grounded. |
| Evidence relevant | Grounded, non-runbook evidence that mentions a signal of the injected fault (a transparent regex per scenario in `evaluation/scoring.py`, e.g. `QueuePool|idle in transaction|db_pool…` for pool exhaustion). |
| Runbook retrieved / MRR | Whether the scenario's runbook (e.g. RB-002 for pool exhaustion, REF-002 "expected noise" for healthy) is among the documents retrieved, and its reciprocal rank. |
| MCP tool success | Successful tool calls ÷ all tool calls (protocol errors, timeouts, `isError` results and unknown tools count as failures). |
| LLM-chosen tool calls | Follow-up calls the model decided to make (as opposed to the fixed initial calls). |
| Latency | Wall-clock time of the investigation (average and p95). |
| Tokens / cost | Prompt and completion tokens reported by the provider. Local inference costs $0. Claude prices per million tokens are in `agents/llm.py` and are applied only when the Anthropic provider is used. |

A separate **standalone RAG benchmark** (`evaluation/rag_benchmark.py`) runs 26 hand-labelled symptom queries
(wording taken from real telemetry, not runbook titles) and reports hit@1, hit@3, hit@k and MRR.

## Isolation and fairness

* Labels are read only by the harness, after the investigation returns (see `docs/architecture.md`).
* Benchmark investigations use an **empty, per-run** incident-history database and are not saved to it.
* Configurations run sequentially on the same window; nothing an earlier configuration produced is visible to a later one.
* Every raw investigation, including the exact tool outputs each LLM saw, is written to `data/eval_raw/<run>/` (not
  committed because of size). Compact records go to `results/runs/*.jsonl`; aggregates to `results/*.csv|json`.
* MLflow (`data/mlflow/mlflow.db`) logs one parent run per benchmark and one nested run per investigation.
* Scores are a pure function of the raw record. `python -m incidentlens.evaluation.runner --rescore <run_id>`
  recomputes them with the current `scoring.py` without re-running investigations. Two scorer fixes were made
  while the main run was in progress, both found by reading raw records: (1) the db_outage relevance pattern did
  not match the Prometheus alert name `ShopDatabaseHealthCheckFailing`; (2) the grounding check accepted quotes
  stitched from different records (one quoted a log line that never existed), so word coverage must now hold
  within a single tool output. The second fix lowered grounding rates. Every run was re-scored afterwards, so all
  published scores come from the same scorer. (MLflow keeps the metrics as first logged.)

## Threats to validity (read before quoting numbers)

* **Small samples.** Each scenario × configuration cell has 2–3 investigations; the intervals are wide.
* **One environment, six fault types.** The scenarios were designed together with the runbooks; real incidents are messier.
* **The deployment log is shared across episodes.** Incident history is emptied per run, but `get_deployment_history`
  shows the platform's real deployment log, which accumulates during a run: harmless red-herring deploys, the
  invalid-config deploys, and the rollbacks written by the reset step after an invalid-config episode (message
  "Roll back pricing configuration (checkout failures)"). These are realistic operational records and carry no
  scenario label, but in later episodes they are context an investigator may use, or be misled by.
* **Overlapping categories.** `background_worker_failure` ("the worker crashed") and `application_code_bug`
  ("a defect in application code") both describe a worker crashing with `KeyError` on a malformed order, and
  `configuration_error` vs `application_code_bug` both fit a `ValueError` raised in pricing code after a config
  deploy. The benchmark counts only the scenario's designated category as correct; the per-scenario tables show
  which wrong categories were chosen.
* **The categories are coarse.** "Correct" means the right category, not a perfect explanation. Report text is
  available for manual review in the raw records and the dashboard.
* **Grounding is lexical.** A quote can be present in the data and still be misinterpreted. Relevance patterns are
  simple regexes and can be fooled by a quote that mentions the right word in an unrelated context.
* **CPU-only latency.** Absolute latencies reflect a 4 vCPU machine without a GPU (about 8–9 generated tokens/s).
  They would be much lower on a GPU or a hosted API; that was not measured here.
* **One small model.** Conclusions about multi-agent vs single-call designs may not transfer to larger models.
  Claude was not benchmarked because no API key was available.
