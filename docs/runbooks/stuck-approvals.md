# Stuck approvals

**Symptom.** `pending_approvals` keeps rising in `GET /v1/metrics`, or agents report returns that
never complete.

**Impact.** Approvals expire after `GATEWAY_APPROVAL_TTL_SECONDS` (default 900). An expired approval
is denied with `approval_expired` on the next attempt and the agent must start a new request.

1. List the queue: `GET /v1/intents` as the operator and filter `status == "pending_approval"`;
   sort by `approval.expires_at`.
2. Decide each one with `POST /v1/intents/{id}/approval` using the `plan_hash` shown on the intent.
   An approval is refused if the plan, policy version or eligibility changed since it was
   planned; that is expected, not a fault.
3. If no operator is available, say so to the requesting agents. Do not lengthen the TTL to hide
   the backlog; that weakens the approval binding.
4. If the backlog is caused by a policy change that made every return need approval, see
   [policy-rollback.md](policy-rollback.md).

**Blocked.** Operator staffing hours, the operator-wait target and the escalation path are
owner decisions.
