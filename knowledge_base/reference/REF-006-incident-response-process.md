---
id: REF-006
title: Incident response process and safe remediation principles
doc_type: reference
components: [process]
failure_modes: []
last_reviewed: 2026-11-01
references:
  - https://sre.google/sre-book/managing-incidents/
  - https://response.pagerduty.com/
---

# Incident response process and safe remediation principles

## Severity
- **SEV1**: checkout and browsing broken for most customers (e.g. database down).
- **SEV2**: a core flow broken or badly degraded (checkout failing or slow,
  fulfilment stopped).
- **SEV3**: partial degradation with a workaround.

## Safe remediation principles
1. Prefer reversible, low-blast-radius actions first: roll back a change, restart
   a single stateless process, fail over.
2. Actions that kill sessions, delete data, change capacity or touch payment
   flows require approval from the incident commander.
3. Never "fix" a symptom by disabling monitoring or alerts.
4. Verify each action against the signal that alerted, and record it in the
   incident timeline.
5. State uncertainty explicitly. A clearly labelled hypothesis is better than a
   confident wrong root cause.

## Post-incident
Write a blameless review: timeline, root cause, contributing factors, detection
gap, and follow-up actions with owners.
