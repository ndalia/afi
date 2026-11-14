# Policy rollback

**Symptom.** Denials jump, or approvals all come back `policy_changed`, right after a policy save.

**How policy versions work.** `PATCH /v1/policies` requires the current `version`, rejects a stale
one with `409 policy_version_conflict`, increments the version, and clears the tenant's read
cache. Approvals planned under an older version are refused with `policy_changed`.

1. Read the current policy: `GET /v1/policies`.
2. Find the previous values: the last good policy is in the deploy or change record. The
   gateway keeps only the current policy row, not its history.
3. Roll forward to the old values: `PATCH /v1/policies {"version": <current>, ...old values}`.
   That produces a new version, so the approvals planned under the bad version are refused
   and their agents must re-plan. That is intended.
4. Confirm the denial mix returns to normal in `policy.denied` events.

**Blocked.** Policy history, review before save and who may change policy are product and owner
decisions.
