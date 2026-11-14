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
3. Stop new writes for the affected tenant by requiring approval:
   `PATCH /v1/policies {"version": <current>, "require_return_approval": true}`. New returns
   then wait for an operator instead of reaching the provider. (A dedicated write kill switch
   is being designed with bot 04; until then this is the available control.)
4. When the provider recovers, reconcile each uncertain intent following `reconciliation.md`.
5. Restore the previous policy (see [policy-rollback.md](policy-rollback.md)).

**Blocked.** Provider status pages, vendor escalation contacts and quota dashboards depend on
the pilot provider choice.
