# Durable execution and reconciliation

Status: **design plus reference implementation**. `gateway/workflows/` (pure lifecycle, retry and
preflight rules) and `gateway/workers/` (worker, store and connector ports, in-memory reference
store) are implemented and tested in `tests/recovery/`. They are **not yet wired into
`gateway/engine.py`**: the demo still calls the connector inline and reconciles manually. Wiring
waits for the connector boundary (01), delegated-access revalidation (02) and the PostgreSQL
ledger (03), and then for an engine slot from the integration lead.

The gateway does not claim exactly-once provider effects. It claims something narrower that can be
tested: each operation is sent under one stable operation key, a possibly committed write is
resolved only by reading the provider, and every crash ends as verified completion, known safe
failure, or visible unresolved work.

## Dispatch design

There is one design: a transactional outbox drained by workers. No workflow engine.

1. The intent transaction that accepts or approves a plan inserts the operation row (`prepared`,
   `next_attempt_at = now`) with its operation key, pinned `write_connector_id`,
   `verify_connector_id`, workflow version and connector version. `enqueue` is idempotent per
   `(tenant_id, operation_key)`, so duplicate delivery returns the existing row; reusing a key with a
   different request raises `IdempotencyConflict`.
2. A worker `claim`s a due row (`FOR UPDATE SKIP LOCKED` in PostgreSQL). The claim sets
   `lease_owner` and `lease_expires_at` and increments `lease_token`, the fencing token.
3. The worker runs preflight (below). It then writes `prepared -> dispatching` with a
   compare-and-set on state and lease token. **This write is the commit boundary.**
4. Only after the marker commits does the worker call the connector with the operation key.
5. The worker classifies the result and writes the next state with the same compare-and-set. If
   the lease expired or another worker re-claimed the row, the write is refused (`StaleLease`) and
   the late result is dropped. Verification will reconcile it.

A crash before step 3 leaves a `prepared` row whose lease expires, so it is claimed and dispatched
again, still under the same key. A crash after step 3 leaves a `dispatching` row whose lease
expires. The verify worker claims it, records `lease_expired -> unknown`, and reads the provider.
It never dispatches it again.

## States

| State | Meaning | Public v1 status |
| --- | --- | --- |
| `prepared` | Persisted, never sent, or proven not sent | `verification_pending` |
| `dispatching` | Marker committed; the provider may hold the effect | `verification_pending` |
| `awaiting_verification` | Provider reported acceptance; postcondition not yet read | `verification_pending` |
| `unknown` | Outcome uncertain (timeout, crash, unclassified error) | `verification_pending` |
| `escalated` | Automatic verification exhausted or contradicted; an operator owns it | `verification_pending` |
| `verified` | Authoritative read matched the request | `succeeded` |
| `failed` | Known rejection, or authoritative absence after an uncertain outcome | `failed` |
| `aborted` | Stopped before dispatch: preflight, cancellation, or exhausted safe retries | `failed` with error code |

Terminal states are `verified`, `failed` and `aborted` (`lifecycle.TERMINAL`). Anything else is
**unresolved**, and a second mutation of the same business resource must be denied while it lasts
(finding F-01, guarded in 01's engine work as `order_operation_unresolved`).

Transitions (`gateway/workflows/lifecycle.py`, the only table workers and stores may apply):

| From | Event | To |
| --- | --- | --- |
| prepared | dispatch_claimed | dispatching |
| prepared | preflight_failed / cancelled | aborted |
| dispatching | not_sent (SafePreDispatchFailure, attempts left) | prepared |
| dispatching | dispatch_abandoned (SafePreDispatchFailure, last attempt) | aborted |
| dispatching | provider_accepted | awaiting_verification |
| dispatching | provider_rejected (KnownRejection) | failed |
| dispatching | outcome_ambiguous / lease_expired | unknown |
| awaiting_verification, unknown, escalated | verified | verified |
| unknown | confirmed_absent | failed |
| awaiting_verification | confirmed_absent | escalated (success then absence is a contradiction) |
| awaiting_verification, unknown | evidence_invalid / attempts_exhausted | escalated |
| escalated | operator_confirmed_effect | verified |
| escalated | operator_confirmed_absent | failed |

Only `dispatching -> prepared` reopens a dispatch, and only when the connector proves the request
never left the gateway. No transition gives a possibly committed operation a new key.

## Error classes and retry rules

The connector boundary (01) raises five classes. `gateway/workflows/retry.py` maps them:

| Class | During dispatch | During verification |
| --- | --- | --- |
| `KnownRejection` | `failed` | n/a |
| `SafePreDispatchFailure` | back to `prepared`, same key, after `max(backoff, Retry-After)`; `aborted` after `max_dispatch_attempts` | n/a |
| `AmbiguousOutcome`, or any unclassified exception | `unknown`, verify after backoff | n/a |
| `InvalidEvidence` | treated as ambiguous | `escalated` immediately |
| `VerificationUnavailable` | treated as ambiguous | retry with backoff, then `escalated` |

Absence is confirmed only when the connector descriptor sets `absence_authoritative_after_seconds`
and that long has passed since `first_dispatched_at`, the dispatch that could have committed (a
`SafePreDispatchFailure` clears it, since nothing reached the provider). Before then, absence is retried like an
outage. With no setting, absence never proves failure and the operation escalates. Verification is
bounded by `max_verification_attempts` and `max_unresolved_age_seconds`. Backoff is exponential
with jitter derived from the operation id and attempt, so it is reproducible and bounded.

A connector whose write is not `idempotent_by_key`, or whose verifier cannot `lookup_by_key`, is
refused for autonomous dispatch (`connector_not_idempotent` / `connector_cannot_reconcile`).

## Preflight before every dispatch

`gateway/workflows/preflight.py` re-checks current facts, not the facts from planning time:
delegation grant and scope (02's request-free `revalidate(tenant_id, grant_id, capability, now)`),
the writes kill switch, the pinned workflow and connector versions, an exact approval bound to the
current plan hash and not expired, an unchanged policy version, current eligibility, and the
customer's fee constraint. The kill switch, unsupported versions, an unregistered pinned connector and a spent provider write budget
(`provider_budget_exhausted`, taken last and only when nothing else blocks; while it is spent,
preflight skips the provider eligibility read and the row cannot be sent) **hold** the row in
`prepared`. Every other violation **aborts** it with that code. A hold never hides an abort, and an
aborted row records the abort's reason, never a hold reason. Preflight runs as the `guard` of the
`prepared -> dispatching` transition, inside the store's write lock (in-memory and SQLite) or the same
transaction (PostgreSQL, with the grant row `FOR SHARE` and revocation taking `FOR UPDATE`), so a
revocation commits either before the marker, and aborts it, or after the marker, and reconciliation
continues.

In PostgreSQL, the preflight reads and the `dispatching` compare-and-set must run in one
transaction. The remaining window is revocation that lands after the marker commits and before the
provider call. The lease length bounds it. That write is then reconciled, not prevented.

## Writes disabled, investigation allowed

The kill switch only blocks `prepared -> dispatching`. Verify claims, operator reconciliation
(`Worker.reconcile`) and escalated reads keep working, so an incident can stop new effects and
still resolve the ones in flight.

Writes are on only while both switches are: `GATEWAY_WRITES_ENABLED` (global, read at startup;
any value but `true` or `false` refuses to start) and the tenant's row in `write_controls`
(`PUT /v1/controls/writes`, `policy_editor`, records who and when). While either is off, new
`returns.create` intents and approvals answer `503 writes_disabled` and record nothing; a
prepared row is held through `Engine.facts`, which holds the tenant row `FOR SHARE`; a flip
locks that row first, so a flip and a dispatch marker serialize, including a tenant's first pause. In SQLite mode the inline write rechecks the switch after
approval and aborts the operation unsent. The switch route skips the write-concurrency slot, so
it works while writes are saturated.

## Versions and deployment

Each operation pins its workflow version and connector version at enqueue. A worker dispatches only
rows whose pinned pair it supports, and holds the others. Deploys must therefore be additive: ship
workers that support both the old and new pairs, switch enqueue to the new pair, and remove the old
pair only when no unresolved row still pins it. Verification always uses the operation's pinned
`verify_connector_id`. Switching providers during an unresolved mutation is not allowed.

## Cancellation

`lifecycle.cancellation_effect`: cancelling a `prepared` operation aborts it. Cancelling a possibly
committed operation is recorded, and reconciliation continues: cancellation never claims to reverse
a provider effect. Reversing one is a separate business capability, such as a refund or a return
cancellation, with its own plan and approval.

## Integration once 01, 02 and 03 land

1. 03 (done): `gateway/persistence/operation_store.PostgresOperationStore` implements
   `gateway.workers.ports.OperationStore` on the ledger's `operations` table and passes
   `tests/recovery/test_memory_store.StoreContract`. The outbox is its cross-tenant due index, the
   `dispatching` write holds the grant row `FOR SHARE`, and transitions are recorded as intent events.
2. 01 (done): `gateway/workers/commerce.CommerceConnectors` is the one adapter from 01's
   `ReturnWriter` / `ReturnVerifier` to the worker's `OperationConnector`. It resolves the connectors
   through `pinned_writer` / `pinned_verifier` using the pin in `request["connector_pin"]`, takes
   guarantees from the pinned descriptor, and maps 01's typed errors to `Outcome`. Every call passes
   the operation's own customer in `CommerceContext`, so a verifier never runs without one.
3. 02: an `AuthoritySource` builds `DispatchFacts` from `revalidate` plus the policy and approval
   rows.
4. Engine slot (integration lead): approval and auto-approval `enqueue` instead of calling the
   connector inline, and manual reconcile calls `Worker.reconcile`. The public status mapping above
   stays as it is.

## Decisions needed from a human

These are open, and the code uses placeholders that do not stand in for a decision:

- Retry and backoff limits per connector (`RetryPolicy` defaults are 3 dispatch attempts, 10
  verification attempts, 24 hours, and 5 seconds × 3 up to 15 minutes).
- The settle window (`absence_authoritative_after_seconds`) for each real provider. It needs
  evidence from that provider's consistency guarantees.
- Who owns escalated operations, how they are notified, and the response-time target.
- Which operator role may record `operator_confirmed_effect` or `operator_confirmed_absent`, and
  whether that needs a second person.
- Whether an approval that expires while its row is held (kill switch, version or a spent provider
  write budget) should abort, as it does now, or be extended.
- Lease length compared with each provider's request timeout.
- Who may flip the write kill switch. `policy_editor` is the interim permission; a dedicated
  role, a second person, or a runtime global switch (today it needs a restart) are open.
- Whether flipping the kill switch, or a tenant staying paused, alerts anyone, and whom.
- Whether customers or agents get a cancellation API, and what it promises.
