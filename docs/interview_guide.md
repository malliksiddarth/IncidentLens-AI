# Technical walkthrough (interview guide)

A structured way to explain IncidentLens AI in 5, 15 or 45 minutes, with the design decisions, trade-offs and
honest limitations an interviewer is likely to probe.

## The 60-second pitch

> On-call engineers lose the first 20–40 minutes of an incident correlating logs, metrics, traces and recent changes,
> then searching runbooks. IncidentLens is a prototype that does that first pass automatically. Four LangGraph
> agents (logs, metrics, runbooks, root cause) investigate **real telemetry** from a small e-commerce platform
> through a **read-only MCP server**, ground their recommendations in a **RAG** index of runbooks, and produce a
> validated report with verbatim evidence, alternatives, uncertainty and safe remediation. I inject six kinds of
> real failure and benchmark three architectures (single call, single call with tools + RAG, multi-agent) on
> accuracy, evidence grounding, false positives, latency and tokens. Everything runs free on a CPU with a 3B
> open-weights model, and Claude is an optional provider.

## What to show (demo order)

1. **Overview** page: healthy platform, live Prometheus charts.
2. **Incident Simulator**: inject `db_pool_exhaustion`, start medium traffic, and show the Overview going red
   (pool 10/10, 503s, the `ShopDatabaseHealthCheckFailing` alert).
3. Start a multi-agent investigation, then switch to **AI Investigation** to watch the agents. While it runs, open
   **Live Logs** and search `QueuePool`: this is the same raw data the agents see through MCP.
4. Walk through the report: category, evidence quotes, runbook citations (RB-002), remediation marked
   `requires_approval`, alternative hypotheses, uncertainty.
5. **Evaluation** page: measured benchmark, by scenario, RAG benchmark, and the methodology tab.
6. Reset the environment from the simulator.

## Architecture talking points

* **Why MCP rather than function calls?** The observability tools are a separate process with a protocol boundary:
  any MCP client (Claude Desktop, an IDE, another agent framework) can use them, tool schemas are discoverable
  (`list_tools`), and read-only behaviour is declared (`readOnlyHint`) and enforced by the server's code, not by
  prompt instructions. The client handles timeouts, bounded retries for transport errors only, and records
  every call for audit.
* **Why LangGraph?** The workflow has a fixed shape with one fan-out/fan-in (logs ∥ metrics → runbooks → synthesis).
  A typed `StateGraph` makes that explicit, runs the specialists concurrently, and keeps each node independently
  testable (`tests/test_graph_degradation.py` runs the whole graph with a scripted LLM and a fake toolbox).
* **Agent autonomy is bounded on purpose.** Each specialist gets a deterministic first batch of evidence, then
  one turn where the LLM may call up to two more tools or say DONE. Small models wander when given open-ended
  loops; this keeps latency predictable and still demonstrates real model-driven tool use (tracked as
  "LLM-chosen tool calls" in the benchmark).
* **Structured output everywhere.** Pydantic schemas become JSON Schemas: Ollama enforces them with a grammar, and
  Claude's `output_config.format` constrains its output. Responses are validated, with one repair attempt. String
  fields carry `maxLength`. The first end-to-end run showed why: the 3B model looped inside a quote string until
  the token limit and every agent degraded. After bounding the strings and removing a repetitive SQLAlchemy
  suffix from the telemetry summaries, the same call finished normally (694 tokens, `done_reason=stop`) instead
  of hitting the 900-token cap mid-string.
* **Graceful degradation.** Any agent can fail without killing the investigation. A deterministic fallback
  summarises raw tool data, the report records `degraded_agents`, and confidence drops to 0 if synthesis fails.
* **RAG design.** The 18 documents were written for this architecture. Chunks are section-aware with overlap and
  the title prefixed. Retrieval uses metadata filters (component, doc type) with an unfiltered fallback and a
  per-document cap for diversity. Citations carry doc id, section and path. The Runbook agent extracts the
  numbered remediation steps so the Root Cause agent cites procedures rather than paraphrasing them.
* **A retrieval bug found end to end.** In a pool-exhaustion smoke run the Runbook agent searched only with the
  LLM's paraphrase ("persistent database connection issues…"), retrieved the triage, config and gateway runbooks
  but not RB-002, and the report then recommended a config rollback. The verbatim pattern
  (`QueuePool limit of size 5 overflow 5 reached…`) ranks RB-002 first. Fix: always add a query built from the observed
  log patterns and fuse the rankings with reciprocal-rank fusion (unit-tested in `tests/test_graph_degradation.py`).
  The standalone RAG benchmark did not catch this because it tests the retriever with good queries, not the agent's
  query planning.
* **A false-positive source found by the benchmark.** The first benchmark investigation (healthy scenario, single
  LLM) reported "payment gateway is slow" while quoting only normal values. Part of the cause was the metric
  summariser: its "first anomalous" flag used a unit-blind minimum change of 0.05, so a 0.14 s order age and a
  traffic-driven rise in worker throughput were labelled anomalous. Each catalog metric now has a minimum change in
  its own unit and a "worse" direction (e.g. throughput only alarms when it drops). The aborted run was discarded
  and the benchmark restarted, so every configuration saw the same summariser.
* **Ground-truth isolation** is the property that makes the evaluation meaningful. There are five layers: a
  separate directory, a reader-level guard, chaos endpoints excluded from telemetry, a filtered MCP-server
  environment, and a static import test. In addition, benchmark runs use an empty incident-history DB.

## Evaluation talking points

* Three configurations on **the same incident window**, so the comparison is paired.
* **Accuracy alone is misleading** for LLM investigators. A model can name the right category for the wrong reasons.
  So the benchmark also checks whether each evidence quote exists in the data the model actually received
  (grounding) and whether it relates to the injected fault (relevance), and runbook text does not count as
  telemetry evidence. Reading raw records showed that a lenient check (80% of the words anywhere in the data) let
  through quotes stitched from different records, including one log line that never existed. The check now
  requires one single tool output, and all runs were re-scored.
* **False positives matter**: the healthy scenario (including harmless deployments as red herrings) measures
  whether the system invents incidents from normal noise (404/422/402 responses).
* **Honest reporting**: small samples, Wilson intervals, raw records kept, failures and degraded runs counted.
  See `results/EVALUATION_REPORT.md` for the measured numbers and their caveats. Do not quote them without the
  sample sizes.

## Likely questions and answers

**How would this run in production?** The MCP server would wrap real backends (Loki/Elasticsearch, Prometheus or
Mimir, Tempo/Jaeger, the deploy system, the incident tracker) with service-account credentials and per-tool rate
limits. Investigations would be triggered by Alertmanager webhooks with the alert's time window, reports posted
to the incident channel, and remediation kept advisory (human approval) until trust is earned. A GPU-backed or hosted model
endpoint would be needed to bring latency down from minutes (not measured here).

**Why not let the agents run remediation?** Wrong remediation during an incident is expensive. The prototype marks
risky steps `requires_approval=true` and never exposes write tools. Automated, reversible actions (rollback of
a config the system itself just shipped) would be a later step, behind policy and audit.

**What fails today?** Measured, not guessed: with the 3B model every configuration called the healthy scenario an
incident (6/6, always "downstream latency"), and no configuration got the invalid-config fault (0/6), even when the
deployment record showing a `pricing.tax_rate` change seconds before the first `ValueError` was in its context.
Accuracy was 7/12, 6/12 and 6/12 for the three configurations, so the multi-agent design did not pay for its ~2.5×
latency at this model size. It was the only design that separated a database outage from pool exhaustion in both
runs, and it missed both worker failures. Self-reported confidence was ~0.8 whether right or wrong. The plumbing
held: 0 failed or degraded runs out of 36 and 100% MCP tool success.

**So why multi-agent, if it did not win?** The benchmark exists to answer that question, and with a 3B model on
CPU the answer is "not yet". What the decomposition does buy, measurably: per-agent findings you can inspect when
the verdict is wrong (that is how the db_outage and invalid_config failures were diagnosed), isolated degradation
(an agent that fails falls back without killing the run), and parallel Log/Metrics analysis. The next experiments
would be a stronger model for the Root Cause agent only, and deterministic change correlation and SLO context in
the tool outputs, measured with the same harness. I would not claim an accuracy benefit until those runs show one.

**Would a smaller model do?** The 1.5B model scored the same 3 of 6 on one repetition, in half the time (168 s vs
343 s). But it answered "connection pool exhaustion" in 4 of the 6 investigations, healthy included, so the equal
accuracy hides a strong default answer, not equal skill. Accuracy alone would have told the wrong story here. The
per-scenario breakdown is what showed it.

**How do you know the agents aren't just pattern-matching your runbooks?** Runbook retrieval happens after the
specialists have already analysed the telemetry, runbook quotes are not counted as evidence, and the
configuration without RAG (config 1) is part of the comparison.

**Cost?** $0 with local models. The Claude provider records token usage and prices it from a table in
`agents/llm.py`, but it was not benchmarked because no API key was available.
