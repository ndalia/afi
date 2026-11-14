# Bot 01 — Typed commerce boundary and independent fake provider

Implement the provider boundary needed to separate the gateway from its current SQLite fixtures. Follow `docs/devin/README.md` and coordinate with 00, 03, 04, and 05.

## Ownership

Own `gateway/connectors.py`, new `gateway/commerce/` modules, `tests/commerce/`, and `tests/fake_provider/`. Engine integration requires an exclusive shared-file slot from 00. Bot 05 owns the real-provider adapter, not this bot. Bot 03 owns database infrastructure.

## Work

- Define typed product search, permitted order read, ownership evidence, eligibility evidence, return creation, and authoritative verification/reconciliation methods.
- Move fixture-specific read and eligibility access out of the engine through those methods. Keep the existing local mock behavior available.
- Define classified known rejection, safe pre-dispatch failure, ambiguous outcome, invalid evidence, and unavailable verification. A timeout alone must not assert that a write failed.
- Build an independently runnable fake HTTP provider with separate storage. Support deterministic injection of commit-then-timeout, no-result timeout, stale reads, conflicts, duplicate requests, malformed evidence, and temporary verifier outage.
- Document operation key scope/retention and the fake's limits. Do not generalize its guarantees to a real commerce provider.

## Acceptance

- Existing local workflows and authorization tests pass through the new boundary.
- Cross-process HTTP tests demonstrate the gateway cannot roll back a committed fake-provider effect with its own transaction.
- Stable operation keys reconcile the original record without a second create; unavailable evidence leaves a visible unresolved operation.
- Provider fields and private records are filtered to the authorized tenant/customer; provider output never supplies authority.

Deliver the connector contract, runnable fake-provider instructions, tests, and the interface handoff to 04/05. Do not add live credentials or cloud dependencies to local startup.
