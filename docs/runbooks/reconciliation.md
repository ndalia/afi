# Runbook: unresolved operations

Applies once the durable worker (see `docs/durable-execution.md`) is wired in. Until then, the demo
uses `POST /v1/intents/{id}/reconcile`.

## What you will see

Public intent status `verification_pending`, with operation state `dispatching`,
`awaiting_verification`, `unknown` or `escalated`. While it lasts, new mutations of the same
business resource are denied with `order_operation_unresolved`.

## Rules

- **Never resend the write.** Do not create a new operation, key, or provider request to "fix" an
  unresolved one. The provider may already hold the effect.
- **Never switch providers** for an unresolved operation.
- Cancelling an unresolved operation does not undo anything. Reversal is a separate plan, such as
  a refund or a return cancellation, with its own approval.

## Steps

1. Find the operation by intent id. Note its `operation_key`, `first_dispatched_at`,
   `verify_attempts` and `last_error_class`.
2. `unknown` or `awaiting_verification` with `next_attempt_at` set: the verify worker owns it. Wait,
   unless the age limit is near.
3. `escalated`: run operator reconciliation, which reads the provider by `operation_key` through the
   pinned verify connector. It works with writes disabled.
   - Found and matching: the operation becomes `verified`.
   - Found but mismatched (`verification_mismatch`): stop. Compare the provider record with the
     stored request and escalate to the business owner. Do not verify it.
   - Verifier unavailable: leave it escalated and retry after the provider recovers.
4. If the provider cannot be read by key, check the provider console with the operation key. Then
   record `operator_confirmed_effect` (with the provider reference) or `operator_confirmed_absent`
   (only with authoritative evidence of absence). Who may record these is an open decision; see
   the design doc.
5. During an incident, turn off writes (the kill switch) first. Dispatch stops. Verification and
   reconciliation continue.
