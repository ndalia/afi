# Operator runbooks

These runbooks cover the local reference gateway as it exists today: SQLite, fixed demo
identities, the mock commerce connector and manual reconciliation. Every step uses an
endpoint or table that exists in this repository. Steps that need a production component
(paging, a secret store, a hosted database, a real provider) are marked **Blocked** and
list the decision in [launch-blockers.md](launch-blockers.md); they are not invented here.

Reconciliation of ambiguous writes is owned by the durable-execution work and lives in
`reconciliation.md` (bot 04). [unresolved-writes.md](unresolved-writes.md) covers only
detection and escalation and hands off to it.

## Signals and alerts

No alerting system is selected, so no alert below fires anywhere yet. Each row names the
signal the gateway already exposes so an alert can be wired once a monitoring stack and an
on-call owner exist. Thresholds are proposals for the pilot, not measured targets.

| Alert | Signal available today | Proposed condition | Owner | Runbook |
|---|---|---|---|---|
| Provider outage | `verification.required` events with `reason` `provider_timeout`/`provider_error`; `failed_intents` | 3+ in 5 min for one tenant | Unassigned | [provider-outage.md](provider-outage.md) |
| Delegation revoked | `policy.denied` events with `code` `delegation_revoked` | any | Unassigned | [revocation.md](revocation.md) |
| Stuck approvals | `pending_approvals` in `GET /v1/metrics`; approval `expires_at` | oldest pending > 50% of `GATEWAY_APPROVAL_TTL_SECONDS` | Unassigned | [stuck-approvals.md](stuck-approvals.md) |
| Unresolved writes | `verification_pending` in `GET /v1/metrics` | any older than 15 min | Unassigned | [unresolved-writes.md](unresolved-writes.md) |
| Reconciliation backlog | repeated `verification.pending` events per intent | 3+ attempts on one intent, or 5+ pending intents | Unassigned | [unresolved-writes.md](unresolved-writes.md) |
| Access incident | 401/403 rate in access logs; `resource_not_accessible` denials | sustained spike per principal | Unassigned | [access-incident.md](access-incident.md) |
| Throttling / writes paused | 429 `rate_limited`/`write_concurrency_exceeded` and 503 `limiter_unavailable` in access logs | any 503; sustained 429s for one tenant | Unassigned | [limits-and-backpressure.md](limits-and-backpressure.md) |
| Policy regression | `policy.denied` mix or `policy_changed` denials after a policy save | denial rate doubles within 15 min of a save | Unassigned | [policy-rollback.md](policy-rollback.md) |

Every alert needs a named owner, a paging route and an acknowledgement target before a
pilot launches; all are open decisions.

## Reading the evidence locally

The SQL in these runbooks runs against `data/gateway.db` (`GATEWAY_DB_PATH`); the image does not
ship the `sqlite3` CLI, so the examples use Python's built-in module.

```bash
python -c "import sqlite3; print(sqlite3.connect('data/gateway.db').execute(\"SELECT type, COUNT(*) FROM events WHERE tenant_id='maison_demo' GROUP BY type\").fetchall())"
curl -s -H 'Authorization: Bearer demo-operator-key' localhost:8000/v1/metrics
```

`GET /v1/metrics` is checked against these stored rows by
`tests/operations/test_metrics_reconciliation.py`.
