# Unresolved writes and reconciliation backlog

**Symptom.** `verification_pending` is non-zero in `GET /v1/metrics`, or one intent collects
repeated `verification.pending` events (a reconciliation attempt found no authoritative result).

**Rule.** An unresolved write is neither a success nor a failure. Never retry it, never mark it
failed by hand, and never route it to a different provider while it is unresolved.

1. List them: `SELECT id, created_at FROM intents WHERE tenant_id=? AND status='verification_pending' ORDER BY created_at`.
2. Count attempts per intent: `SELECT intent_id, COUNT(*) FROM events WHERE type='verification.pending' GROUP BY intent_id`.
3. Reconcile with `POST /v1/intents/{id}/reconcile` (an investigation path that stays
   available when writes are paused), following `reconciliation.md`.
4. If the provider cannot answer, follow [provider-outage.md](provider-outage.md) and escalate
   intents that pass the attempt or age limit to the owner. The customer must not be told the
   return succeeded or failed until it is verified.

**Blocked.** Attempt and age limits, automatic reconciliation scheduling and escalation
ownership belong to the durable-execution work (bot 04).
