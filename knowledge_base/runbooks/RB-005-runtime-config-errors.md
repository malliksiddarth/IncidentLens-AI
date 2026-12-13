---
id: RB-005
title: Checkout failures after a runtime configuration change
doc_type: runbook
components: [shop-api, configuration, deployment]
failure_modes: [configuration_error]
severity: SEV2
last_reviewed: 2026-11-22
references:
  - https://docs.pydantic.dev/latest/concepts/validators/
  - https://sre.google/sre-book/reliable-product-launches/
---

# Checkout failures after a runtime configuration change

## When to use this runbook
shop-api hot-reloads `data/runtime/app_config.json` (pricing, order limits,
catalog, payment timeouts, feature flags) whenever it changes. Changes are made
only through the deployment tool and are recorded in the deployment history.
Values are not strictly validated at reload time, so a malformed value surfaces
as runtime exceptions in the code path that uses it.

## Symptoms
- shop-api logs INFO `Runtime configuration reloaded` with a new
  `config_version`, followed within seconds by ERROR
  `Unhandled exception while processing request` with a `ValueError` /
  `TypeError` / `KeyError` stack trace pointing into configuration-consuming code
  (e.g. `_compute_totals` → `float(pricing["tax_rate"])` →
  `could not convert string to float`).
- `POST /orders` returns 500 for every checkout; read-only routes (`/products`)
  are unaffected, so `error_rate` rises to roughly the checkout share of traffic.
- `get_service_health` → `shop_api.body.config_version` shows the new version.
- Database, worker and payment-gateway metrics are normal.
- `get_deployment_history` shows a `config` deployment whose `changed_keys`
  match the failing code path, shortly before the first error.

## Diagnosis
1. Correlate: compare the timestamp of the most recent `config` deployment with
   the first occurrence (`first_seen`) of the new exception pattern.
2. Match `changed_keys` (e.g. `pricing.tax_rate`) with the failing function in
   the stack trace.
3. Confirm with `get_error_traces`: error spans on `POST /orders` with the same
   exception type and no database or dependency errors.

## Remediation
1. Roll back the configuration (low risk, fastest):
   `python -m incidentlens.environment.deploy rollback`.
2. Verify: a new `Runtime configuration reloaded` log with the previous version,
   `POST /orders` succeeds again, `error_rate` back to baseline.
3. Fix the value in the config repository (e.g. `tax_rate: 0.08`, a number, not
   `"8%"`) and redeploy after review.
4. Follow-up: add schema validation (Pydantic model with types and ranges) in the
   deployment pipeline so malformed values are rejected before rollout.

## Safety notes
- Prefer rollback over hot-editing the live config file.
- Restarting shop-api does not help: it reloads the same bad configuration.
