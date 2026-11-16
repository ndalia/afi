# Provider outage

**Symptom.** Return writes end in `verification_pending` with a `verification.required`
event whose `reason` is `provider_timeout` or `provider_error`, or in `failed` with
`provider_conflict`. Reads may start returning errors from the connector.

**Impact.** A timed-out write may or may not have created a return. The gateway records it as
uncertain and never retries it on its own.

1. Confirm scope: `SELECT data FROM events WHERE type='verification.required' AND tenant_id=? ORDER BY id DESC LIMIT 20`.
   One tenant or all tenants? One provider or all?
2. Do **not** resubmit affected intents with a new idempotency key. That can create a
   duplicate return. Leave them in `verification_pending`.
3. Stop new writes for the affected tenant: `PUT /v1/controls/writes {"writes_enabled": false}`.
   New returns and approvals are refused and prepared ones stay held; reads and reconciliation
   keep working. To stop every tenant, restart with `GATEWAY_WRITES_ENABLED=false`.
4. When the provider recovers, reconcile each uncertain intent following `reconciliation.md`.
5. Turn writes back on: `PUT /v1/controls/writes {"writes_enabled": true}`.

**Access refused, not an outage.** `authorization_required`, `reauthorization_required`,
`insufficient_scope` or `provider_throttled` (on a read as HTTP 503, on a write as a `failed`
intent) mean the provider answered and processed nothing. The company must reconnect, reauthorize
or grant the missing scope, or the caller waits out `Retry-After`; then submit a new intent. None
of these is retried by the gateway. See
[connector access errors](../commerce-connectors.md#connector-access-errors).

**Blocked.** Provider status pages, vendor escalation contacts and quota dashboards depend on
the pilot provider choice.
