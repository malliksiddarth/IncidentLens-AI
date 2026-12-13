---
id: RB-006
title: Deciding whether to roll back a deployment
doc_type: runbook
components: [deployment, shop-api, configuration]
failure_modes: [configuration_error, application_code_bug]
severity: SEV3
last_reviewed: 2026-11-15
references:
  - https://sre.google/workbook/canarying-releases/
  - https://sre.google/sre-book/emergency-response/
---

# Deciding whether to roll back a deployment

## Principle
"What changed?" is the first question in any incident. But a deployment that
happened near an incident is a *hypothesis*, not proof. Many deployments are
harmless (feature-flag tweaks, page-size changes, version bumps).

## Evidence that a deployment caused the incident
- The first error/latency anomaly starts **after** the deployment timestamp
  (usually within seconds to a few minutes for config hot-reloads).
- The failing code path consumes the `changed_keys` of that deployment, or the
  stack traces point into code shipped in that release.
- No independent infrastructure cause exists (database reachable, dependencies
  healthy, worker up).

## Evidence against
- The anomaly started **before** the deployment.
- Errors are infrastructure-level (connection refused to PostgreSQL, dependency
  timeouts) that a config change to unrelated keys cannot explain.
- The changed keys (e.g. `catalog.page_size`, `features.recommendations_v2`) are
  unrelated to the failing route.

## Procedure
1. List recent changes with `get_deployment_history`.
2. Correlate timestamps with `first_anomalous_at` from `query_metrics` and
   `first_seen` of new error patterns from `get_application_logs`.
3. If the evidence supports it, roll back:
   `python -m incidentlens.environment.deploy rollback` (config) or redeploy the
   previous release version (code).
4. Verify recovery on the same signals that alerted.

## Safety notes
- Rollbacks are generally low risk, but they still require approval from the
  incident commander when they also revert unrelated fixes.
