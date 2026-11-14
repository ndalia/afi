# Delegation or credential revocation

**Symptom.** `policy.denied` events with `code` `delegation_revoked`, or a credential that must
be withdrawn (leaked key, ended customer delegation, departed operator).

**What the gateway does today.** Approval and execution re-check the original customer
delegation (`Engine._check_return`). An intent approved under a delegation that has since
been removed is denied with `delegation_revoked`, not executed.

1. Identify the principal: access log `principal_id`/`tenant_id`, and
   `SELECT id, status FROM intents WHERE principal_id=? AND status IN ('pending_approval','verification_pending')`.
2. Remove the credential. Locally the demo identities are fixed in `gateway/auth.py`
   (`DEMO_PRINCIPALS`) and change only by a code change and restart.
3. Pending approvals for that principal are denied on the next approval attempt; deny them
   explicitly with `POST /v1/intents/{id}/approval {"decision": "deny", ...}` to clear the queue.
4. Writes already in `verification_pending` are still reconciled: the side effect may exist.
5. Review the access logs for the principal from the suspected exposure time onward
   (see [access-incident.md](access-incident.md)).

**Blocked.** Real revocation (identity-provider session kill, key rotation in a secret
store, revocation latency target) depends on the identity-provider and secret-store choices.
