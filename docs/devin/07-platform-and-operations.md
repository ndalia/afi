# Bot 07 — Company-agent observability, outcome reporting, and operations

Build the observability pillar of the company agent behind the inbound agent protocol (MCP or A2A, not yet chosen). An operator must be able to explain a request from its external-agent entry point through knowledge, planning, policy, routing, provider execution, and verified outcome. Follow `docs/devin/README.md`, `docs/company-agent-platform.md`, and `docs/website-integrations.md`. Infrastructure work supports this product behavior; a collection of logs and deployment files alone does not complete this assignment.

## Ownership and integration points

Own `gateway/observability/`, `gateway/limits/`, `tests/operations/`, `.github/workflows/`, `infra/`, `docs/runbooks/` except Bot 04's reconciliation runbook, `Dockerfile`, and `compose.yaml`. Coordinate app/config/schema/dependency edits with Bot 00; do not build a separate journey ledger alongside Bot 03's source of truth.

Agree event contracts with Bot 09 (inbound MCP), Bot 02 (authority), Bot 13 (knowledge), Bot 14 (company-agent runtime), Bot 04 (execution), Bot 15 (cache/routing), Bot 05 (provider), and Bot 16 (optimization). Bot 06 renders the console; deliver real query/report contracts and sample records to it. Bot 08 independently reconciles telemetry against authoritative state.

## 1. One correlated journey across all six pillars

Propagate a server-created trace identity across the request, persisted journey, planner steps, approvals, outbox/worker messages, connector attempts, and reconciliation. External trace IDs are hints, not trusted tenant identity or authorization. A later poll/reconciliation request gets its own request trace while remaining linked to the original journey and operation.

Record these stages when they occur, including blocked/error/wait outcomes:

| Stage | Required structured evidence |
| --- | --- |
| MCP/HTTP ingress | Transport/version, safe client identity, request acceptance, idempotency replay/conflict |
| Authentication/authorization | Tenant/client/customer/grant references, decision code, required scope; no raw token |
| Knowledge retrieval | Source/revision IDs, permitted audience, freshness outcome, retrieval duration, citations |
| Planning/clarification | Planner/version, selected typed capability/step graph, missing fields, safe decision summary |
| Policy/approval | Policy version, constraints, plan digest, decision actor/time, expiry/stale reason, wait duration |
| Cache/routing | Lookup eligibility, hit/miss/stale rejection, route/binding versions, selected adapter/account, safe selection reason |
| Provider execution | Stable operation reference, attempt classification, request duration, redacted provider reference, known usage/cost |
| Verification/recovery | Source/method/version, matched postcondition, unresolved reason, reconciliation attempts, next owner/action |
| Final/partial outcome | Status, verified effects, safe next step, receipt IDs, duration/cost coverage |
| Optimization | Proposal/evaluation/publication version and actor, rollout cohort, observed result/rollback linkage |

Every record needs event ID, tenant, journey/intent/operation/step IDs where applicable, actor kind/reference, stage, timestamp, schema version, safe reason code, and relevant source/policy/capability/workflow/connector versions. Preserve links across asynchronous execution without requiring a worker's in-memory span to survive a restart.

Record bounded explanations and evidence references. Do not record private model chain-of-thought, raw prompts containing private customer data by default, provider credentials, bearer tokens, or unrestricted request/response bodies. Permit authorized diagnostic detail only through a reviewed redaction/retention contract. Page/source content remains untrusted text, including in exported traces.

## 2. Product dashboards and query contracts

Deliver tenant-scoped, role-checked APIs consumed by Bot 06 for a journey timeline, stage breakdown, safe trace export, operational queue, and outcome dashboard. Use server pagination/filtering by time, transport/client, capability, connection, policy/connector version, status, and environment. Database-derived lifecycle facts remain authoritative if a disposable metrics backend loses samples.

The journey view must answer who asked, on whose behalf, which sources informed the plan, what policy applied, what was approved, which route/account ran, what changed, what was verified, and what blocks progress. Pending work needs age, assigned owner, next scheduled check, last evidence, and permitted action. Partial outcomes must expose completed effects separately from remaining steps.

Agree and publish metric definitions before writing charts:

- **Eligible authorized requests:** unique logical requests that pass required input, authority, capability, and business-eligibility checks in the reporting cohort. Count idempotent replay once. Report exclusions and reasons; do not classify a provider/planner failure as policy-ineligible to improve the denominator.
- **Verified fulfillment rate:** eligible requests whose required postconditions are authoritatively verified, divided by eligible requests. Report incomplete/unresolved cohorts and age explicitly; completed-only cohorts must be labeled with their selection rule.
- Report malformed, denied, unsupported, approval-pending, partial, failed, and unresolved work separately with stable reason breakdowns.
- Report p50/p95 gateway overhead, planning/provider durations, total elapsed time, approval wait, human touches, provider attempts/throttling, and unresolved-write age. State which distributions exclude human waiting.
- Report cache eligibility/hit/stale-rejection rates, route decisions/read fallbacks, and duplicate effects prevented versus observed idempotent replays. Do not infer a prevented external effect solely from an HTTP replay.
- Report all known model/provider/connector usage across successful, failed, and unresolved attempts. Show actual metered cost separately from estimates and unavailable components. Cost per verified outcome includes unsuccessful spend for the same cohort; a zero-success denominator is undefined, not zero cost.

Keep mock, synthetic test, authorized provider sandbox, and real customer activity separable in every dashboard/export. A Connection Lab run is not customer adoption. Show currency, time window, denominator, data freshness, and cost completeness alongside metrics.

## 3. Alerts and operational ownership

Implement actionable alerts for unresolved writes past their threshold, verification backlog, unowned stuck journeys, repeated provider/auth failures, unexpected unauthorized dispatch attempts, missing telemetry, and tenant/provider budget exhaustion. Each alert identifies tenant/connection, safe reason, age, runbook, severity, owner, and deduplication/recovery condition. Do not send external notifications until a notification destination is explicitly configured and authorized.

Coordinate with Bot 04 so disabling new writes preserves authorized readback and reconciliation. Trace source/version pinning must explain accepted work across deployments; a changed planner, policy, route, or connector cannot silently reinterpret an in-flight plan. Document provider outage, revocation, stuck approval, suspected access incident, rollback, and backlog runbooks with escalation steps and permitted actions.

## 4. Supporting CI, limits, and deployment

Add CI for local invariants, schema drift, packaging, fake-provider HTTP, actual Postgres, MCP client interaction, and the six-pillar scenario from Bot 08. Secrets must not appear in fork workflows or logs. Keep default local startup model-free and cloud-free, with inspectable local telemetry.

Implement shared tenant/principal budgets, bounded pending work, separate read/write concurrency, provider quotas, and safe backpressure. Preserve accepted ledger records when a limit/metrics service is unavailable. Test noisy-tenant isolation and declare configured failure behavior.

After hosting/secret-store selection, prepare reviewable staging configuration, health checks, migrations, TLS/network controls, backups, restore, and version-compatible rollback. Applying infrastructure or launching live traffic requires a concrete deployment assignment. Do not let this work delay delivering the local journey and dashboard behavior.

## 5. Acceptance and handoff

- An independent MCP request produces one inspectable journey spanning auth, scoped knowledge, typed planning, policy/approval, route/cache, provider attempt, verification, and receipt. Denial, clarification, partial completion, and uncertainty have accurate timelines too.
- A worker crash and later reconciliation retain correlation, stable operation identity, source/version references, and known costs without inventing missing spans or duplicate outcomes.
- A fixed scenario dataset includes success, denial, replay, planner failure, provider failure, approval wait, partial result, cache hit, unresolved write, and failed verification. Assert exact dashboard counts/denominators and cost aggregation against ledger/provider evidence.
- Tests prove cross-tenant query/export isolation, restricted actor visibility, secret redaction, bounded summaries, malicious-text rendering safety, and retention behavior. Unknown cost fields stay unknown.
- Alert tests prove owner assignment, deduplication, escalation threshold, and resolution state. Limiter outages and metric-backend outages do not lose accepted work or authorize an otherwise forbidden write.

Deliver the event/query schemas, sample redacted journey, metric-definition document, working dashboard contracts, fixture-backed reconciliation tests, alert/runbook ownership table, and CI/deployment changes. Supply measured evidence and identify unrun sandbox/restore gates explicitly.
