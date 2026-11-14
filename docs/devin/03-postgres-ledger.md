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
