---
id: RB-010
title: CPU or memory saturation on the application host
doc_type: runbook
components: [host, shop-api, order-worker]
failure_modes: [resource_saturation]
severity: SEV3
last_reviewed: 2026-11-05
references:
  - https://www.brendangregg.com/usemethod.html
  - https://prometheus.io/docs/guides/node-exporter/
---

# CPU or memory saturation on the application host

## Symptoms
- Latency rises on every route at once, including trivial ones such as
  `/health`, roughly in proportion to load.
- No new exception types in the logs; SQL and payment spans are not the dominant
  share of slow traces — time is spent in the application itself.
- Process restarts without stack traces (OOM kills) — check `dmesg` and
  `docker events`.

## Diagnosis (USE method)
For CPU, memory, disk and network check **U**tilisation, **S**aturation (run
queue, swap) and **E**rrors. Use `top`, `vmstat 1`, `free -m`, `docker stats`.

## Remediation
- Reduce load (rate limiting at the edge), scale out, or move noisy batch jobs.
- Investigate memory growth before simply raising limits.

## Note
This sample environment does not export host metrics to Prometheus; rule this
cause in or out from latency shape and traces.
