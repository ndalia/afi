# Bot 07 — CI, operational controls, limits, and observability

Prepare a supportable pilot environment and measurable operating behavior. Follow `docs/devin/README.md`; coordinate runtime/storage/identity contracts with 00/02/03/04.

## Ownership

Own `.github/workflows/`, `infra/`, `gateway/observability/`, `gateway/limits/`, `tests/operations/`, `docs/runbooks/` except reconciliation, `Dockerfile`, and `compose.yaml`. Coordinate shared app/config/dependencies through 00.

## Work

- Add CI for local invariants, schema drift, packaging, and separately configured Postgres/fake-provider integration tests. Never expose credentials in fork workflows or logs.
- After the hosting/secret-store choice, prepare reviewable staging configuration, TLS/network boundaries, health checks, migration steps, versioned rollback, managed secrets, and backup/restore procedures. Preparing infrastructure does not authorize applying it.
- Implement shared tenant/principal limits, bounded pending work, read/write concurrency and provider budgets with backpressure. Define failure behavior when shared infrastructure is unavailable; preserve accepted operation records.
- Add request/operation trace correlation and redacted structured logs. Measure verified outcomes with an explicit eligible denominator, separate denial/malformed rates, pending age, latency, operator wait, provider calls, cache behavior, and known cost components. Unknown costs remain unknown.
- Add alerts and runbooks for provider outage, revocation, stuck approvals, unresolved writes, access incidents, policy rollback, and reconciliation backlog. Coordinate kill-switch enforcement with 04.

## Acceptance

Test noisy-tenant isolation, provider quota exhaustion, limiter outages, redaction, metric reconciliation against stored events, and disabled-write behavior that still permits investigation. Exercise restore in an authorized disposable environment and document actual evidence. Keep local demo startup independent of shared services.

Deliver CI, deploy/rollback and restore instructions, alert ownership requirements, measured results, and explicit infrastructure/launch blockers. No public deployment without a separate concrete authorization.
