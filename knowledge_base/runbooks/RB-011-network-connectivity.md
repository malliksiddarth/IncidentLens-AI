---
id: RB-011
title: Network connectivity problems between services
doc_type: runbook
components: [network, shop-api, payment-gateway, database]
failure_modes: [network_issue]
severity: SEV2
last_reviewed: 2026-11-05
references:
  - https://www.python-httpx.org/exceptions/
  - https://www.postgresql.org/docs/16/libpq-connect.html#LIBPQ-CONNECT-CONNECT-TIMEOUT
---

# Network connectivity problems between services

## Symptoms
- Errors such as `ConnectTimeout`, `Name or service not known`, `No route to host`
  or `timeout expired` when connecting (as opposed to *connection refused*, which
  means the host answered but nothing listens on the port).
- Several dependencies fail at the same time from the same client host.

## Diagnosis
- Compare: is only one dependency unreachable (that dependency is down) or are
  all of them (local network/DNS problem)?
- `getent hosts <name>`, `nc -vz <host> <port>`, check recent firewall changes.

## Remediation
- Restore DNS/firewall rules; fail over to a healthy zone if available.

## Note
In the single-host sample environment, true network partitions are unlikely;
`Connection refused` on port 5432 almost always means PostgreSQL is down (RB-001).
