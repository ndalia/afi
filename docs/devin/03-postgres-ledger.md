# Bot 03 — PostgreSQL persistence and migration safety

Implement production persistence without making a database service mandatory for the local demo. Follow `docs/devin/README.md`; agree repository interfaces with 00/01/02/04 first.

## Ownership

Own `gateway/db.py`, new `gateway/persistence/`, `migrations/`, and `tests/persistence/`. Coordinate shared engine/config/dependency edits through 00. Bot 04 owns dispatch behavior; this bot owns its transactional storage primitives.

## Work

- Introduce reviewed migrations for tenant-scoped intents, grants, immutable policies/plans, approvals, operations, verification evidence, ordered events, idempotency records, and the transactional outbox required by 04.
- Preserve stable request fingerprints, operation identities, appropriate uniqueness constraints, and atomic state transitions under concurrent independent connections.
- Require tenant/authenticated context in repository methods. Document database privileges and any row-level isolation strategy, including pooled-connection reset behavior.
- Pin accepted work to resolvable policy/workflow/connector versions. Support optimistic policy publication and approval invalidation.
- Define migration/bootstrap and rollback compatibility. Specify whether existing SQLite demo data is migrated or intentionally remains demo-only; never silently discard or reinterpret accepted operations.
- Add pooling, transaction boundaries, indexes for actual access paths, and a repeatable disposable Postgres test environment.

## Acceptance

Run tests against actual Postgres, not a SQLite substitute: cross-tenant access, concurrent key conflicts, concurrent operation claims, stale policy edits, transaction rollback, and durable outbox acceptance. Exercise upgrade from the prior schema and document rollback limits. Preserve the cloud-free SQLite demo suite.

Deliver migrations, repository contracts, test setup, migration evidence, and the atomic outbox/claim API to 04. Never claim production recovery from unit mocks alone.

## Expanded platform persistence

Coordinate tenant-scoped records for website inspection evidence; integration connections and immutable account/binding revisions; readiness checks; lab run/report references; knowledge sources, audience and revisions; company-agent interaction/clarification/plan steps; trace correlation; route/cache policy versions; and optimization proposals/reviews/rollouts. Reuse existing intent/operation/evidence storage for lab and MCP execution rather than creating competing ledgers.

Agree minimal fields and access paths with bot 11–16 before migrations. Persist executable versions and foreign/unique constraints that prevent cross-tenant relationships, account substitution, duplicate step dispatch and stale approval reuse. Mutable latest connection health must not overwrite the identity/version pinned by accepted operations. Store secret references only.

Test cross-tenant relationships, concurrent revision/publication conflicts, clarification replay, operation/outbox atomicity, rejected stale bindings and migration compatibility for existing starter records. Add indexes based on the actual connection/journey/worker queries; do not prebuild unused schemas. See `docs/company-agent-platform.md` and `docs/website-integrations.md`.
