# Bot 15 — Authorized caching and connector routing

## Mission

Implement the caching/routing pillar: avoid unnecessary work while preserving identity, freshness, constraints, and verification. Read `docs/company-agent-platform.md` and shared rules. You are not alone in the codebase.

## Ownership

Own `gateway/cache/`, `gateway/routing/`, `tests/cache_routing/`, and `docs/cache-routing.md`. Coordinate adapter contracts with bot 01, authority with bot 02, operations with bot 04, knowledge with bot 13, runtime with bot 14, metrics with bot 07, and proposed tuning with bot 16. Shared engine/config edits require00's slot.

## Work

- Define explicit cacheability/freshness per capability and knowledge artifact. Start with exact structured reads; never use a response cache to satisfy a new write or approval.
- Key entries by tenant, customer/audience/resource scope, capability/schema/input, provider account/connection/binding/connector revisions, source/policy revisions as applicable, and freshness rules.
- Check current grant, ownership, capability availability, and resource scope before cache access. Support source revocation, relevant writes, policy/config changes, and disconnect invalidation; expose source/as-of/expiry/cache reason.
- Preserve the distinction between idempotency replay of a durable operation and read-cache reuse. Metrics must count them separately.
- Define route eligibility from reviewed bindings: supported outcome/schema, intended provider account/resources, auth, fee/currency constraints, freshness, retry behavior, verifier, environment, and current health.
- Choose among equivalent eligible read routes with deterministic reviewed rules, recording candidates rejected and selected route/revision/reason. Do not choose weaker evidence for cost or availability.
- Support bounded read failure fallback only where equivalent authority/freshness can be established. A possibly committed mutation is pinned to its original operation and route until authoritative reconciliation.
- Keep local implementations available without Redis/cloud. Shared production caching can be integrated through bot 07's selected infrastructure; accepted operations never depend on a disposable cache.

## Acceptance and evidence

Use independently running fixture adapters to demonstrate an authorized hit, TTL expiry, cross-tenant/customer miss/denial, grant revocation despite warm cache, ownership transfer, source/config invalidation, route ineligibility, safe read fallback, and no write failover while uncertain.

Measure provider calls/cache hit/stale-rejection/route decisions against the same workload with caching disabled. Report latency/cost only when measured. Verify metrics against events and expose them to bot 06/07. Tests must prove that reads are correct, not merely that hit rate increased.

Deliver cache/route policies, invalidation contracts, fixtures, comparative results, and known consistency limits. Semantic private-data caches and autonomous route changes are outside this first increment;16 may propose evaluated changes later.
