# Bot 04 — Durable execution, reconciliation, and recovery

Make accepted work survive process failure without duplicating uncertain external effects. Follow `docs/devin/README.md`. Design with 00 now; implementation depends on 01's connector and 03's transactional ledger.

## Ownership

Own new `gateway/workflows/`, `gateway/workers/`, `tests/recovery/`, and `docs/runbooks/reconciliation.md`. Shared engine/app/config integration needs 00's exclusive slot. Do not implement a competing persistence layer.

## Work

- With 00, select the smallest durable dispatch design that satisfies the pilot: an outbox-backed worker or an explicitly selected workflow engine. Do not introduce both.
- Atomically persist accepted operation intent and dispatch records. Claim work using durable concurrency controls; preserve operation keys across duplicate delivery, restart, and lease expiry.
- Revalidate grant, capability availability, exact approval, expiry, policy, current eligibility, and customer constraints before dispatch. Define the authority/commit boundary and provider precondition limits.
- Classify retries. Reconcile a possibly committed write before any further mutation; absent evidence may require continued uncertainty and operator escalation.
- Schedule bounded verification attempts with backoff, age/attempt limits, and escalation ownership. Disabling new writes must preserve authorized investigation/reconciliation.
- Pin workflow/connector versions for in-flight work and document deploy compatibility. Define cancellation without implying it reverses a completed effect.

## Acceptance

Kill API/worker before dispatch, during dispatch, after provider commit, and before local confirmation using 01's independent fake. Test duplicate delivery, concurrent approvals, stale claims, late responses, revoked authority, provider throttling, and verifier outage. Each result must be verified completion, known safe failure, or visible unresolved work; no blind retry or second effect.

Deliver worker commands, state-transition/retry rules, crash-test evidence, and runbooks. Distributed exactly-once effects are not an acceptance claim.

## Company-agent and lab execution integration

The company agent behind the inbound agent protocol (MCP or A2A, not yet chosen) and the connection lab are callers of this service. Extend plan/operation contracts with connection/provider-account/binding revisions, capability/connector/workflow versions, resource bounds and step dependencies. A mapping/account/scope change invalidates affected undispatched approvals; it cannot redirect an unresolved operation to a replacement account.

Coordinate bounded multi-step lifecycle with bot 14, including required input, approval wait, cancellation, partial effects, and permitted next steps. Persist each operation before dispatch and stop dependent mutations when a prior postcondition is uncertain. A preview never writes and cannot be reused as approval after its facts change. Reconciliation checks the original pinned provider reference.

Demonstrate the same authorized fixture action from REST, MCP and lab, with one ledger and independent effect counts. Exercise knowledge/planner unavailability, changed account/binding, stale policy, budget exhaustion, worker restart and provider commit followed by response loss. Emit per-step trace evidence to bot 07. Read `docs/company-agent-platform.md` and `docs/website-integrations.md`.
