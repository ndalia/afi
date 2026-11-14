# Integration log

Owner: bot 00 (integration lead). The agreed interfaces, shared-file slots, merge order and open human decisions for the controlled pilot. Each bot's own PR is the source of truth for its implementation; this file records only cross-bot agreements.

## Baseline (main @ e6cef3f, 2026-11-13)

`python -m pip install -e .` into a new Python 3.12 virtual environment, then `python -m unittest discover -s tests -v`: 47 tests, OK. Behavior is still the local demo: fixed demo keys, shared SQLite, mock commerce, manual reconciliation.

## Target shape: any company, their own systems

External agents send structured intent, identity and constraints to one business interface. The gateway owns authorization, policy, approval, the operation ledger and verification. Each company's existing systems sit behind typed connectors that a **company profile** selects:

| Layer | Owner | What makes it company-specific |
| --- | --- | --- |
| Company profile (`gateway/company.py`, `GATEWAY_COMPANY_CONFIG`) | 00 | Tenant, environment (`mock`/`sandbox`/`live`), currency, enabled capabilities, connectors, and read/write/verify bindings. Holds credential references only. |
| Connector registry and contract | 01 | `ConnectorRegistry.from_profile(profile, factories)` resolves the bindings to connector instances by `kind`. |
| `http` connector kind | 01 | One documented JSON wire protocol for a company's existing API or a Zapier/Pipedream hook. |
| Provider kinds (for example `shopify`) | 05 | A provider-specific adapter behind the same contract. |
| Identity and grants | 02 | Delegated customer grants and operator permissions, per tenant. |
| Ledger | 03 | Tenant-scoped repositories and an outbox; SQLite stays demo-only. |
| Durable execution | 04 | Outbox worker, operation state machine, reconciliation. |

Onboarding a new company should mean writing a profile and, at most, one adapter. It should not require changes to the engine.

## Agreed interfaces (v1)

**Connector contract (01).** Every call takes a server-derived `CommerceContext(tenant_id, customer_id)`.
- Methods: `search_products`, `get_order` (customer-filtered; `None` means not accessible and never leaks existence), `order_evidence` (ownership, delivery and existing-return facts with `as_of`/source), `create_return(ReturnRequest(order_id, reason, fee_cents, currency, operation_key))`, and `find_return(operation_key)` (authoritative verification).
- Outcomes:
  - `KnownRejection(code)`: the provider did not commit.
  - `SafePreDispatchFailure`: never sent; the same key may retry; may carry `retry_after`.
  - `AmbiguousOutcome`: may have committed, including timeouts; reconcile first.
  - `InvalidEvidence`: malformed or out-of-tenant output.
  - `VerificationUnavailable`: the lookup could not run; distinct from an authoritative not-found.
  - `AmbiguousWrite` and `BusinessConflict` remain as aliases.
- Each connector descriptor declares `idempotent_by_key`, `lookup_by_key` and `absence_authoritative_after_seconds` (`None` means absence never proves non-commit).
- v1 money is integer `fee_cents` plus `currency`; only `USD` is accepted.
- v1 returns are whole-order.

**Contract v2 proposal (05, to ratify by 00 and 01).** ISO 4217 minor units, and line-item returns with fulfillment line references, quantities and already-returned quantities. Nothing codes against v2 until it is ratified here.

**Identity (02).**
- Context: Principal-compatible fields (`tenant_id`, `principal_id`, `role`, `customer_id`, `scopes`) plus `grant_id`, `client_id` and `permissions`.
- Operator permissions: `viewer` (GET intents, metrics, policies, workspace), `reviewer` (approval, reconcile), `policy_editor` (PATCH policies) and `connector_admin` (connector configuration).
- Worker-safe recheck: `gateway.identity.revalidate(store, tenant_id, grant_id, capability, now, resource=None) -> GrantCheck`.

**Ledger (03).**
- `TenantContext` is the first argument of every tenant method. Each transaction runs `SET LOCAL app.tenant_id` under forced RLS.
- Methods:
  - `accept_intent`: raises `IdempotencyConflict`.
  - `save_intent`: optimistic; raises `StaleWrite`.
  - `append_event`.
  - `publish_policy`: immutable versions; marks older pending approvals stale in the same transaction.
  - `record_plan` and `decide_approval` (compare-and-set).
  - Grants: `put_grant`, `get_grant`, `revoke_grant`.
  - `prepare_operation`: writes the operation and its outbox row atomically.
  - `claim_outbox(worker_id, kind, lease_seconds, limit) -> [Claim(operation, lease_token)]`.
  - `transition_operation(ctx, op_id, expected_state, to_state, lease_token=None, **fields) -> bool`.
  - `schedule(ctx, op_id, next_attempt_at)` and `record_evidence`.

**Durable execution (04).**
- Operation states: `prepared → dispatching → awaiting_verification | unknown → verified`.
- Terminal states: `failed` (known rejection, no effect) and `aborted` (never dispatched).
- `escalated` is visible unresolved work owned by an operator.
- The commit boundary is the committed `dispatching` marker. After it, recovery reconciles by the same operation key and never re-sends under a new key.
- Operations pin `grant_id`, `write_connector_id`, `verify_connector_id`, `workflow_version` and `connector_version`. On SQLite these go in the operation request JSON; in Postgres they are columns.

**Public API.**
- Intent statuses do not change in v1: `dispatching`, `awaiting_verification`, `unknown` and `escalated` surface as `verification_pending`, and `aborted` surfaces as `failed` with its error code.
- `GET /v1/workspace` (operator, `viewer`) describes the company profile without credentials or URLs.

**Limits and observability (07).** Limits are keyed on the authenticated `(tenant_id, principal_id)` and never on the request body. Writes fail closed when the limiter backend is unavailable; reads are allowed.

## Shared-file slots and merge order

Only the listed holder edits a shared file. The next holder rebases after the previous PR merges.

| File | Order |
| --- | --- |
| `gateway/app.py`, `gateway/config.py` | 07 middleware and limits → 00 company profile and `/v1/workspace` → 01 registry wiring → 02 auth dependency → 03 ledger wiring → 04 worker |
| `gateway/engine.py` | 01 read boundary and registry (held now) → 02 grant recheck → 03 repositories → 04 dispatch |
| `gateway/models.py`, `docs/openapi.json` | 00 (workspace models); later changes through 00 |
| `pyproject.toml` | 03 `postgres` extra → 06 `ui` extra |
| `gateway/db.py` | 03 only; no SQLite schema change is needed for connector pinning |

Bots 09 (transport) and 10 (model intake) stay unstarted until their start conditions are met.

## Open human decisions

These block live or sandbox work. Contract and test work continues without them. D-numbers refer to the provider decisions in [docs/connectors/README.md](../connectors/README.md); D3–D6 and D9 apply once D1 is made.

| Decision | Blocks |
| --- | --- |
| Pilot merchant and its commerce provider (D1; Shopify is researched, not chosen) and a merchant-owned test shop (D2) | 05's read-only adapter under `gateway/providers/`; live `create_return` |
| Write path and safety for the selected provider (D7). Shopify `returnCreate` has no idempotency key or client reference, so under v1 the pilot profile leaves `returns.create` out | Binding the write role; v2 line items and `order_diff` |
| Manual-only writes (D10): whether a write binding under `reconcile_by="none"` is acceptable, with every ambiguous outcome going to manual review | Binding writes on a provider without key or order-diff reconciliation |
| Identity provider, client registration, operator login, customer-to-account mapping | 02 provider integration, 06 authenticated console |
| Database vendor and hosting, secret store, cloud host | 03 production deployment, 07 staging infrastructure |
| Currency and fee policy beyond USD, region, line-item scope, return window (D8) | Contract v2 `Money` |
| External agent client and protocol (MCP or A2A) | 09 |
| Measured need, model provider, data use, spend limit | 10 |
| Consented cohort, operating staff, live-pilot launch | Release |
| Guarantee settings for `companies/example-http.json` (idempotent by key, lookup by key, retention), which depend on the real API behind it | Binding `returns.create` on the sample http company; it stays unbound |
| Intent list pagination and filtering contract | 06 console journeys list beyond the first page |
| Connector-admin routes (`connector_admin` permission) | 06 connector-admin console surface |
| Session expiry for operator sessions (demo keys return `expires_at: null`) | 06 session-expiry display |
| Who may flip the write kill switch (`policy_editor` for now) and alerting when it is flipped (none for now) | Deployment |

## Cross-brief follow-ups

Engineering gaps that span briefs. None of them needs a human decision.

| Gap | Owner | State |
| --- | --- | --- |
| Contract v2 in `contract.py`/`registry.py`, as ratified in [#7](https://github.com/ndalia/afi/pull/7) | 01 | waits on D1, D7, D8 |

## PR tracker

Integrated during the GitHub Actions billing outage (2026-11-13), on full local verification recorded on each PR: the suite against PostgreSQL 16, OpenAPI drift and Devin Review. CI is to be rerun on main and on each of these once billing is restored.

| PR | Bot | Depends on | State |
| --- | --- | --- | --- |
| [#4](https://github.com/ndalia/afi/pull/4) CI | 07 | none | merged |
| [#12](https://github.com/ndalia/afi/pull/12) connector contract and per-tenant registry | 01 | none | merged |
| [#14](https://github.com/ndalia/afi/pull/14) company profiles, bindings, `GET /v1/workspace` | 00 | #12 | merged |
| [#15](https://github.com/ndalia/afi/pull/15) durable operation lifecycle and outbox worker | 04 | none | merged |
| [#18](https://github.com/ndalia/afi/pull/18) PostgreSQL ledger | 03 | none | merged |
| [#19](https://github.com/ndalia/afi/pull/19) `http` connector and fake provider | 01 | #12 | merged |
| [#21](https://github.com/ndalia/afi/pull/21) unresolved-order guard | 01 | #15 | merged |
| [#22](https://github.com/ndalia/afi/pull/22) company setup page | 06 | #14 | merged |
| [#26](https://github.com/ndalia/afi/pull/26) operator permission dependency and session view | 02 | #10 | merged |
| [#27](https://github.com/ndalia/afi/pull/27) empty credential reported as missing | 00 | #14 | merged |
| [#28](https://github.com/ndalia/afi/pull/28) / [#29](https://github.com/ndalia/afi/pull/29) PostgreSQL operation and OAuth state stores | 03 | #18 | merged |
| [#30](https://github.com/ndalia/afi/pull/30) engine through the connector registry | 01 | #14, #19 | merged |
| [#33](https://github.com/ndalia/afi/pull/33) operator permissions on routes, `GET /v1/session` | 02 | #26, #30 | merged |
| [#34](https://github.com/ndalia/afi/pull/34) `EngineStore` port | 03 | #30 | merged |
| [#31](https://github.com/ndalia/afi/pull/31) per-role console | 06 | #33 | merged |
| [#32](https://github.com/ndalia/afi/pull/32) stored-intent order access via the connector | 01 | #34 | merged |
| [#36](https://github.com/ndalia/afi/pull/36) metrics from verified operations | 01 | #32 | merged |
| [#35](https://github.com/ndalia/afi/pull/35) engine on the PostgreSQL ledger, worker-only dispatch | 03 | #34, #32, #36 | merged |
| [#37](https://github.com/ndalia/afi/pull/37) deny an ineligible order even when the preflight read outlasts the lease | 03 | #35 | merged |
| [#38](https://github.com/ndalia/afi/pull/38) CP 06 and CP 01 through the running gateway | 08 | #19, #30 | merged |
| [#7](https://github.com/ndalia/afi/pull/7) Shopify research and contract v2 proposal (ratified by 01) | 05 | #12 | merged |
| [#40](https://github.com/ndalia/afi/pull/40) `grant_id` on operations; a revoked grant ends `denied`/`delegation_revoked` | 02 | #35 | merged |
| [#39](https://github.com/ndalia/afi/pull/39) per-tenant and global `writes_enabled` kill switch | kill-switch session | #35 | merged |
| [#42](https://github.com/ndalia/afi/pull/42) request ids on intent events; per-tenant, per-connector provider write budget that holds dispatch | 07 | #39, #40 | merged |
| [#44](https://github.com/ndalia/afi/pull/44) skip the provider eligibility read while the write budget is spent (the row holds); budget holds added to the "approval expires while held" decision | 07 | #42 | merged |

## November 14 update — core MCP interface

The expanded product specification makes inbound MCP a core engineering deliverable. This supersedes the earlier instruction in this log to leave bot 09 unstarted until a commercial client/protocol choice. A configured merchant/client remains necessary for real pilot validation, not for implementing the interface against controlled fixtures.

The `mcp` optional extra pins official SDK 2.3.0. `GATEWAY_MCP_ENABLED=true` enables `/mcp/` with three customer-agent tools: capabilities, typed request, and status. Tools call existing HTTP routes through an in-process ASGI bridge rather than dispatching directly to connectors. The transport reuses the demo credential boundary, refuses operators, retains SDK Host/Origin protections, and preserves request correlation. Non-demo startup still refuses; no OAuth or arbitrary website access is implied.

Validation: 465 discovered tests, 358 passed and 107 skipped in the local Python 3.14 environment with the MCP extra. New SDK/ASGI boundary tests and a separate MCP client → gateway process → HTTP provider process test cover isolation, scopes, exact replay/conflict, missing input, operator separation, write kill switch, commit-then-timeout, authoritative reconciliation and one observed provider effect. Database/browser configuration-dependent suites remain skipped. OpenAPI is unchanged for the default REST application.

Next integration priorities are production identity wiring, the website/OpenAPI onboarding work in PR #46, and the bounded company-agent/knowledge services behind the typed MCP interface. Keep current provider/account selection gates for real external actions.

## November 14 update — configured identity and public website testing

The application now supports a configured non-demo identity path: OIDC code+PKCE with signed-token checks; owner-provisioned operator/customer mappings; durable cookie sessions and CSRF; registered agent clients; explicit customer consent and one-time opaque agent keys; and grant/account/client rechecks across REST, MCP, cache, replay, approvals and workers. This is an application delegation-key flow, not an OAuth authorization-server implementation or MCP OAuth compliance claim.

Migration0007 adds identity/session/state/token records. The app role can only read account/client mappings; the owner CLI provisions them. PostgreSQL grant/identity reads join the active engine/worker transaction rather than exhausting the pool through nested leases. Plan digests now bind grant IDs; older pending approvals require fresh requests.

Public website inspection is implemented in the company setup screen and `POST /v1/websites/inspect`. It performs bounded public HTTPS reads and reports evidence/readiness explicitly. It does not wire a merchant account or grant private access. A real public homepage was inspected in the UI; fixture providers remain the write-test environment.

Verification:532 discovered,495 passed,37 skipped with real disposable PostgreSQL databases. The clean identity-only installation passed8 login/consent route tests. Actual identity provider name/client registration/callback/account mapping and merchant authorization remain user-supplied configuration gates. See `docs/production-identity.md` and `docs/public-website-testing.md`.
