# Request limits and backpressure

Limits are enforced by `gateway/limits.RequestLimiter` and keyed on the authenticated tenant and
principal. Counts live in process memory: they reset on restart and are not shared between
instances.

| Response | `code` | Meaning |
|---|---|---|
| `429` + `Retry-After` | `rate_limited` | Principal (`GATEWAY_LIMIT_PRINCIPAL_PER_MINUTE`) or tenant (`GATEWAY_LIMIT_TENANT_PER_MINUTE`) window full |
| `429` + `Retry-After` | `write_concurrency_exceeded` | Tenant already has `GATEWAY_LIMIT_MAX_INFLIGHT_WRITES` writes in progress |
| `503` + `Retry-After` | `limiter_unavailable` | Limit store cannot answer: writes paused; reads and reconcile continue |

The outbox worker also holds each tenant to `GATEWAY_LIMIT_PROVIDER_WRITES_PER_MINUTE` writes per
pinned write connector (`gateway/limits/provider.ProviderBudget`). Over budget, preflight holds the
operation in `prepared` with `last_error_class` `provider_budget_exhausted`: nothing is sent, no
attempt is used, and it is retried after the budget window frees (at least the retry policy's hold
delay). While the budget is spent, preflight also skips the provider's eligibility read, so a held
backlog does not turn into provider reads; the local checks (grant, approval, policy, kill switch,
versions) still run and still abort. Verification and reconciliation never spend this budget. Every intent event records the
`request_id` of the call that caused it (null for worker events), matching `X-Request-ID` and the
access log.

## A tenant or agent is being throttled

1. Confirm from access logs: `status` 429 lines grouped by `tenant_id`/`principal_id` (the response `code` is not logged; reproduce with the same credential to see it).
2. A single noisy principal does not consume other tenants' budgets, and a principal rejection
   does not count against its tenant. Throttling one agent is the intended isolation.
3. Ask the agent owner to honour `Retry-After`. Raise a limit only through a configuration
   change and restart. Never raise it to unstick ambiguous writes: those need reconciliation.

## Writes paused (`limiter_unavailable`)

Only a shared limit store raises this. The default in-memory store cannot fail this way.
1. Accepted intents and their records are kept; nothing is rolled back.
2. Operators can still list, read and `POST /v1/intents/{id}/reconcile`.
3. Restore the limit store; writes resume on the next request.

## Provider writes held (`provider_budget_exhausted`)

1. The operation is `prepared` with that `last_error_class` and a future `next_attempt_at`; it is
   not failed and needs no reconciliation.
2. A budget token taken in a dispatch transaction that then rolls back is not returned, so the
   budget can over-count briefly. That errs toward sending less.
3. Raise the budget only within the provider's own quota, through configuration and a restart.

**Blocked.** The shared limit store and its failover target depend on the infrastructure choice in
[launch-blockers.md](launch-blockers.md).
