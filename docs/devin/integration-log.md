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
| `gateway/engine.py` | 02's [#56](https://github.com/ndalia/afi/pull/56) (merged) → 02 grant recheck → 03 repositories → 04 dispatch. Wave 2: no bot edits it except bot 03, and only if runtime connector registration on PostgreSQL cannot avoid it. Any other bot that needs an engine change specifies it for bot 00 |
| `gateway/models.py`, `docs/openapi.json` | 00 (workspace models); later changes through 00. Wave 1: #53's website routes and #54's connection/lab routes are combined on #54 by 00 (merge commit `75afa6a`, regenerated) |
| `pyproject.toml` | 03 `postgres` extra → 06 `ui` extra |
| `gateway/db.py` | 03 only; no SQLite schema change is needed for connector pinning |
| `gateway/persistence/migrations/` | Numbers are taken in merge order: `0007_provisioning_events` is [#57](https://github.com/ndalia/afi/pull/57)'s (merged). Wave 2: only bot 03 adds migrations: `0008` website records ([#64](https://github.com/ndalia/afi/pull/64)), `0009` runtime connector registration ([#66](https://github.com/ndalia/afi/pull/66)). After this wave bot 03 adds `0010` (`agent_requests`, `agent_continuations`) and `0011` (`intake_decisions`). The #48–#50 identity stack's `0007_identity_login` must be renumbered to `0012` or later when it is rebased |
| `pyproject.toml` dependencies (Wave 2) | No new dependency without bot 00 |

Bot 09 may build company tools on the off-by-default MCP adapter. Bot 10 starts with the deterministic planner.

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
| External agent client and protocol: not chosen; MCP and A2A are both acceptable (recorded below). An off-by-default MCP adapter may land meanwhile | 09 beyond the off-by-default MCP adapter |
| Measured need, model provider, data use, spend limit | 10 |
| Consented cohort, operating staff, live-pilot launch | Release |
| Guarantee settings for `companies/example-http.json` (idempotent by key, lookup by key, retention), which depend on the real API behind it | Binding `returns.create` on the sample http company; it stays unbound |
| Intent list pagination and filtering contract | 06 console journeys list beyond the first page |
| Connector-admin routes (`connector_admin` permission) | 06 connector-admin console surface |
| Session expiry for operator sessions (demo keys return `expires_at: null`) | 06 session-expiry display |
| Who may flip the write kill switch (`policy_editor` for now) and alerting when it is flipped (none for now) | Deployment |
| Whether any viewer may trigger [#53](https://github.com/ndalia/afi/pull/53)'s outbound website fetches on hosted deployments (the per-tenant limits are decided, below) | Hosted website inspection |

### Recorded owner decisions

| Date | Decision | Owner's words |
| --- | --- | --- |
| 2026-11-15 | The external agent protocol is not chosen; MCP and A2A are both acceptable. [#47](https://github.com/ndalia/afi/pull/47)'s MCP adapter may land once fixed, off by default (`GATEWAY_MCP_ENABLED=false`, optional `mcp` extra). No doc may describe MCP as the chosen protocol | "Either MCP or A2A is acceptable, nothing is locked in yet. #47's MCP adapter can land once it's fixed, off by default" |
| 2026-11-15 | Slice A D-1 approved: [#53](https://github.com/ndalia/afi/pull/53)'s demo-only fixture allowlist (`GATEWAY_WEBSITE_EGRESS=slice_a_fixture` with exact `GATEWAY_WEBSITE_FIXTURE_ORIGINS`; `public` stays the default) is acceptable | Relayed: "D-1 is approved: #53's demo-only fixture allowlist is acceptable" |
| 2026-11-15 | Slice A D-2 decided ([#55](https://github.com/ndalia/afi/pull/55), F-05): on PostgreSQL a sandbox demo company gets grants only through an explicit provisioning command that creates the grants and records an audit event. Nothing is seeded automatically | Relayed: "a sandbox demo company gets grants through an explicit provisioning command that creates the grants and records an audit event. Nothing is seeded automatically" |
| 2026-11-15 | [#53](https://github.com/ndalia/afi/pull/53)'s per-tenant inspection limits are confirmed: 2 concurrent and 30 per hour. #53 is unchanged | "yes sounds good" (to the relayed proposal) |
| 2026-11-15 | Website records move into the PostgreSQL ledger in a follow-up PR after #53 merges, owned by bot 03 with bot 11 reviewing. Until then #53 stays SQLite-only (tables owned by `WebsiteService`) | "yes sounds good" (to the relayed proposal) |
| 2026-11-15 | Wave 2 (Slice B) starts in parallel with the Wave 1 follow-ups; bot 00 integrates. Bots 03, 13, 14, 10, 09 and 11 start. No A2A this wave; MCP stays off by default | "Both: follow-ups and wave 2 in parallel" |
| 2026-11-15 | No agent-facing policy route for now. Outside agents get `via: "operator_handoff"` from knowledge ([#62](https://github.com/ndalia/afi/pull/62)) for executable policy; the company-agent runtime reads policy in-process from the engine and passes it to the planner | Relayed: "I've decided not to add an agent policy route for now. The company-agent runtime reads policy in-process from the engine and passes it to the planner" |
| 2026-11-15 | The `/v1/agent` error envelope is `{"detail": {...}}`, matching the existing gateway ([#60](https://github.com/ndalia/afi/pull/60)'s doc is updated by bot 14) | Relayed: "Error envelope for /v1/agent: `{\"detail\": {...}}`, matching the existing gateway" |
| 2026-11-15 | `Engine.withdraw`, which cancel needs for a write awaiting approval, is deferred to a later small bot 02 PR; until then cancel returns `409 not_cancellable` | Relayed: "`Engine.withdraw` ... is deferred to a later small bot 02 PR. Until then cancel safely returns `409 not_cancellable`" |
| 2026-11-15 | PostgreSQL tables for `agent_requests`, `agent_continuations` and `intake_decisions` are a bot 03 follow-up after this wave, numbered after `0009` and before the identity stack (now `0010` and `0011`; identity `0012`+) | Relayed: "a bot 03 follow-up after this wave, with migration numbers after 0009 and before the identity stack's 0010+. Renumber as needed" |
| 2026-11-15 | Once [#65](https://github.com/ndalia/afi/pull/65) merges, [#67](https://github.com/ndalia/afi/pull/67) makes bot 10's deterministic `CompanyAgentPlanner` the company-agent runtime's default planner in `app.py`, with the model planner off. `FixturePlanner` stays for tests only, and `/v1/intake/decisions` stays operator-only | Relayed: "#67 will make bot 10's deterministic `CompanyAgentPlanner` the runtime default in `app.py`, with the model off. `FixturePlanner` stays for tests, and `/v1/intake/decisions` stays operator-only" |
| 2026-11-15 | Bot 00 integrates Wave 1 in the order #53 → #54 → #55 → #52 (then #56 → #57); the owner merges. Bot 02 starts now on the engine fixes in its own PR from main and holds `engine.py` | Relayed: "approved bot 00 integrating the wave 1 PRs now"; "approved starting bot 02 now on the engine fixes" |

## Cross-brief follow-ups

Engineering gaps that span briefs. None of them needs a human decision.

| Gap | Owner | State |
| --- | --- | --- |
| Contract v2 in `contract.py`/`registry.py`, as ratified in [#7](https://github.com/ndalia/afi/pull/7) | 01 | waits on D1, D7, D8 |
| Port [#48](https://github.com/ndalia/afi/pull/48)'s `gateway/websites/inspection.py` and tests into Slice A from main; add a persisted tenant-scoped website record (`POST /v1/websites`), a named test-config fixture origin, descriptor fetch through the pinned path, and a per-tenant inspection limit | 11 | open |
| Absorb [#46](https://github.com/ndalia/afi/pull/46)'s `spec.py` as OpenAPI descriptor analysis (proposals only); drop its standalone app | 11 | open |
| Re-implement [#46](https://github.com/ndalia/afi/pull/46)'s `check.py` checks as connection checks on a tenant-owned connection; lab reads go through the engine, never direct connector calls or env-var `credential_ref` from the request | 12 | open |
| Split [#48](https://github.com/ndalia/afi/pull/48)'s delegation rechecks (`_require_delegation`, `grant_id` in the plan hash) into a small `engine.py` PR from main | 02 | open |
| [#50](https://github.com/ndalia/afi/pull/50) writes `realm.json` (client secret, staging passwords) mode 0644 | 07 | open |
| [#49](https://github.com/ndalia/afi/pull/49) `gateway/lab.py` name clashes with brief 12; `demo=True` with an injected identity runtime bypasses the demo+identity startup guard | 02 | open |
| Preview "plan only" race (found in Slice A verification) | 02 | merged in [#56](https://github.com/ndalia/afi/pull/56) (`plan_only=True`) |
| F-06/F-07 ([#55](https://github.com/ndalia/afi/pull/55)): an intent-level provider 429 and a missing write scope are both reported as `provider_conflict`; credential read failures show as `connector_unavailable`. #55 pins these as expected failures | 02 | merged in [#56](https://github.com/ndalia/afi/pull/56): new codes `authorization_required`, `reauthorization_required`, `insufficient_scope`, `provider_throttled` |
| After #55 lands: merge main into #56, update #55's 12 `connector_unavailable` assertions and remove its 4 `expectedFailure`s there | 02 | merged in #56 (no `expectedFailure` left in `tests/e2e`) |
| D-2: PostgreSQL grant-provisioning command for a sandbox demo company (creates grants, records an audit event; no automatic seeding) | 02 | merged in [#57](https://github.com/ndalia/afi/pull/57) (`scripts/provision_demo_grants.py`, migration `0007_provisioning_events`) |
| Move [#55](https://github.com/ndalia/afi/pull/55)'s labelled grant fixture (`seed_demo_grant`) to bot 02's provisioning command and update F-05 | 08 | open (#57 merged) |
| Renumber the #48–#50 identity stack's `0007_identity_login` to `0013` or later (`0008`–`0012` are bot 03's) when it is rebased | 02 | open |
| Move website records (`websites`, `website_inspections`) from `WebsiteService`'s SQLite tables into the PostgreSQL ledger (migration `0008`) | 03 (11 reviews) | merged in [#64](https://github.com/ndalia/afi/pull/64) |
| Runtime connector registration on PostgreSQL (connections published at runtime through #54's `ConnectionRegistry`; migration `0009`, `engine.py` only if unavoidable) | 03 | merged in [#66](https://github.com/ndalia/afi/pull/66) |
| PostgreSQL tables for bot 14's `agent_requests` and `agent_continuations` (migration `0010`) and bot 10's `intake_decisions` (`0011`), after this wave; until then they are SQLite-only | 03 | done: `0010` and `0011`, used when `GATEWAY_DATABASE_URL` is set |
| Connection records (`gateway/connections/store.py`: connections, check runs, lab runs) are still in the gateway's local SQLite store on every backend; only website records (`0008`) and runtime connector versions (`0009`) moved to PostgreSQL in Wave 2 | 03 | done: `0012` (`gateway/connections/postgres.py`), used when `GATEWAY_DATABASE_URL` is set |
| `Engine.withdraw(actor, intent_id)` (own agent principal, `pending_approval` only → intent `denied`, `customer_withdrew`) so cancel can withdraw a write awaiting approval; until then cancel returns `409 not_cancellable` | 02 | done: cancel withdraws the write; the operator can no longer approve it |
| After [#60](https://github.com/ndalia/afi/pull/60) and [#62](https://github.com/ndalia/afi/pull/62) merge, remove the copied contract types in `gateway/intake/agent_contract.py` and import them from `gateway/agent/contract.py` and `gateway/knowledge/schemas.py` | 10 | done: `gateway/intake/agent_contract.py` never reached main; `a6f81b0` (in #67) imports the contract from `gateway.agent` and `gateway.knowledge` |
| Inspection-duration fix in `gateway/websites/` | 11 | merged in [#59](https://github.com/ndalia/afi/pull/59) |
| #54 accepted any well-formed `web_*` id (`PendingWebsiteDirectory`). Now `gateway/app.py` wires `InspectionWebsites(WebsiteService.lookup)`, so a connection needs a website in the same tenant; `discovery_proposal` needs a `connect_account` action for the adapter | 00 | done on #54 (`195335a`) |
| [#55](https://github.com/ndalia/afi/pull/55)'s `LabCase.create` defaults to the unregistered `web_slice_a_storefront`, so 9 lab tests get `404 website_not_found` once #54 checks websites. Register the storefront through `POST /v1/websites` first (as `test_url_to_verified_action` does) | 08 | done on #55 (`4e60734`) |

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

### Drafts triaged before Wave 1 (2026-11-15)

All five rebase cleanly on main `b8c5c63` and pass the suite against PostgreSQL 16 with no OpenAPI drift. None of them is a Slice A dependency; Slice A lands from main.

| PR | Bot | Depends on | State |
| --- | --- | --- | --- |
| [#46](https://github.com/ndalia/afi/pull/46) OpenAPI onboarding prototype | 11, 12 | none | draft; split (`spec.py` → 11, checks → 12), then close |
| [#47](https://github.com/ndalia/afi/pull/47) optional `/mcp` adapter over the same routes | 09 | none | merged (off by default) |
| [#48](https://github.com/ndalia/afi/pull/48) OIDC sessions, delegation rechecks, website inspection | 02, 11 | #47 | draft; split: inspection → 11, rechecks → 02 from main, identity runtime → 02 after the IdP decision |
| [#49](https://github.com/ndalia/afi/pull/49) local Keycloak login lab | 02 | #48 | draft; land after fixes and the IdP decision |
| [#50](https://github.com/ndalia/afi/pull/50) hosted Keycloak staging | 07 | #49 | draft; land after fixes and the hosting decisions |

### Wave 1 (Slice A, 2026-11-15)

All merged; main at `0f33678` (654 tests pass locally). Merge order was **#53 → #54 → #55 → #52 → #56 → #57**. #54 contains #53 through a merge commit, so its diff shows #53's commits until #53 merges.

Final combined validation (bot 00, 2026-11-15, local; GitHub Actions ignored per owner): #54 at `799666b` with #55 at `4e60734` merged on top (clean merge, not pushed).

| Run | Result |
| --- | --- |
| Slice A tests (`test_slice_a_*.py`), minimal install | 71 run, OK (18 PostgreSQL tests skipped; 2 expected failures, F-06/F-07) |
| Slice A tests, `.[postgres,mcp]` on PostgreSQL 16 | 71 run, OK (4 expected failures, F-06/F-07) |
| Full suite, minimal install | 622 run, OK (136 skipped; 2 expected failures) |
| Full suite, `.[postgres,mcp]` on PostgreSQL 16 | 622 run, OK (38 skipped; 4 expected failures) |
| `python -m gateway.websites.walkthrough` | pass |
| `python scripts/connection_lab.py` | pass |
| `python scripts/export_openapi.py` | no drift |

Nothing failed, so nothing was pushed to #53, #54 or #55. The expected failures are removed by bot 02 in #56 after #55 lands.

| PR | Bot | Depends on | State |
| --- | --- | --- | --- |
| [#53](https://github.com/ndalia/afi/pull/53) tenant-scoped websites, bounded public inspection, `website-inspection/v1` | 11 | none | merged |
| [#54](https://github.com/ndalia/afi/pull/54) connections, checks, capability publication, connection lab | 12 | #53 | merged; #53 merged in (`75afa6a`), website store wired (`195335a`); `799666b` (bot 12): `discovery_proposal` needs a completed inspection with a matching integration candidate |
| [#55](https://github.com/ndalia/afi/pull/55) Slice A black-box verification and acceptance matrix | 08 | #53, #54 | merged; website-registration fix in `4e60734` |
| [#52](https://github.com/ndalia/afi/pull/52) triage and Wave 1 log | 00 | none | merged |
| [#56](https://github.com/ndalia/afi/pull/56) engine: preview `plan_only=True`; codes `authorization_required`, `reauthorization_required`, `insufficient_scope`, `provider_throttled` | 02 | #55 | merged |
| [#57](https://github.com/ndalia/afi/pull/57) D-2: `scripts/provision_demo_grants.py`, migration `0007_provisioning_events` | 02 | none | merged |

### Wave 2 (Slice B, 2026-11-15, merged)

Integration and merge order: **[#58](https://github.com/ndalia/afi/pull/58) → [#59](https://github.com/ndalia/afi/pull/59) → [#64](https://github.com/ndalia/afi/pull/64) → [#66](https://github.com/ndalia/afi/pull/66) → [#62](https://github.com/ndalia/afi/pull/62) → [#60](https://github.com/ndalia/afi/pull/60) → [#65](https://github.com/ndalia/afi/pull/65) → [#67](https://github.com/ndalia/afi/pull/67) → [#61](https://github.com/ndalia/afi/pull/61) → [#63](https://github.com/ndalia/afi/pull/63)**. #66 contains #64, #60 is stacked on #62, #65 on #60, and #63 contains #61. The owner approves and merges; bot 00 does not merge.

**All of Wave 2 is merged; main is `40a76d4`.** #60 and #65 merged into their stacked base branches, not into main, so [#68](https://github.com/ndalia/afi/pull/68) (`f028ebd`) brought their reviewed contract and runtime to main. Main's merge commits, in order: #58 `885bc61`, #59 `9a71c2d`, #64 `d32e445`, #66 `f704c18`, #62 `82f7782`, #68 `f028ebd`, #67 `f4bacba`, #61 `294f4da`, #63 `40a76d4`. Deferred past Wave 2 (see Cross-brief follow-ups): `Engine.withdraw` (bot 02; until then cancel returns `409 not_cancellable` while a write awaits approval), PostgreSQL storage for `agent_requests`, `agent_continuations` and `intake_decisions` (bot 03, `0010`/`0011`), and connection records, which are still in SQLite.

Rules that applied to every Wave 2 PR:

- Shared-file edits are minimal and additive, and each one is listed in the PR description.
- No Wave 2 bot edits `engine.py`; a needed change is specified for bot 00. Bot 03 may touch it only if `0009` cannot avoid it.
- Only bot 03 adds migrations: `0008` website records, `0009` runtime connector registration.
- No new dependencies without bot 00.
- No A2A; MCP stays off by default (`GATEWAY_MCP_ENABLED=false`, optional `mcp` extra).
- Bots 14, 13 and 10 publish contracts first; bot 00 reviews them against the engine and approval models before implementation lands.

| Slot | Bot | Depends on | State |
| --- | --- | --- | --- |
| Website records on PostgreSQL (`0008`) | 03 (11 reviews) | none | [#64](https://github.com/ndalia/afi/pull/64) merged (`f962acb`) |
| Runtime connector registration on PostgreSQL (`0009`) | 03 | `0008` | [#66](https://github.com/ndalia/afi/pull/66) merged (`de34edc`; runtime pin reads tenant-scoped in `0009`) |
| Business knowledge | 13 | 03 follow-ups | [#62](https://github.com/ndalia/afi/pull/62) merged (`a940d1b`) |
| Company-agent runtime; contracts-only PR first | 14 | 13 | contracts [#60](https://github.com/ndalia/afi/pull/60) (`3e6b1c7`) and runtime [#65](https://github.com/ndalia/afi/pull/65) (`cd34f14`) reached main through [#68](https://github.com/ndalia/afi/pull/68) |
| Planner, deterministic by default | 10 | 13, 14 contracts | [#67](https://github.com/ndalia/afi/pull/67) merged; it also makes `CompanyAgentPlanner` the runtime default (`a6f81b0`) |
| Standalone HTTP client, then company tools on the off-by-default MCP adapter | 09 | 14, 10 | [#61](https://github.com/ndalia/afi/pull/61) client and [#63](https://github.com/ndalia/afi/pull/63) MCP tools merged |
| Inspection-duration fix | 11 | none | [#59](https://github.com/ndalia/afi/pull/59) merged (`11ce341`) |

#### Pre-merge stack check (2026-11-15, bot 00, local only)

One local merge of main + #58 → #59 `11ce341` → #64 `f962acb` → #66 `de34edc` → #62 `a940d1b` → #60 `3e6b1c7` → #65 `cd34f14` → #67 `707d4b4` → #61 `654aa33` → #63 `bc48572`. Nothing pushed to bot branches.

| Run | Result |
| --- | --- |
| Full suite, minimal install | 855 run, OK (180 skipped) |
| Full suite, extras on PostgreSQL 16 | 855 run, OK (39 skipped) |
| Website, connection-lab and knowledge walkthroughs | all pass |
| Planner evaluations (`--planner deterministic`, `--planner recorded`) | both pass |
| `python scripts/export_openapi.py` | no drift |

Conflicts each PR hits when it merges second (all others merge cleanly in this order):

| PR | Conflicts with | Files | Fix owner | Resolution |
| --- | --- | --- | --- | --- |
| #64 (and #66, which contains it) | #59 | `docs/website-inspection.md`, `tests/websites/test_websites.py` | bot 03 (bot 11 reviews) | Keep #59's whole-job `duration_ms` bullet and test plus #64's lease/status bullets and interrupt test |
| #67 | #62 / #65 | `gateway/app.py`, `docs/openapi.json` | bot 10 | Keep the knowledge and company-agent routers and add the intake service and router; regenerate OpenAPI |

Resolved on main: #67 now passes `IntakeService.runtime_planner()` (`CompanyAgentPlanner`) to `company_agent_router` in `app.py` (`a6f81b0`).

Test-harness note: `tests/transports/agent_fixture.py` starts as a script, so its subprocess imports `gateway` from the installed package, not the checkout. With an editable install pointing at another worktree, 3 `test_http_client` tests and 1 `test_mcp_agent_http` test fail. Run the suites with `PYTHONPATH=<checkout>`.

#### Main verification after Wave 2 (2026-11-15, bot 00, local only)

`main` at `40a76d4`, fresh Python 3.12 virtual environments (`pip install -e .` and `-e '.[postgres,mcp]'`), `PYTHONPATH` set to the checkout.

| Run | Result |
| --- | --- |
| Full suite, minimal install | 859 run, OK (179 skipped) |
| Full suite, extras on PostgreSQL 16 | 859 run, OK (38 skipped) |
| `python -m gateway.websites.walkthrough` | pass |
| `python scripts/connection_lab.py`, SQLite | pass; provider effects 0 before approval, 1 after execute, 1 after replay |
| `python scripts/connection_lab.py`, PostgreSQL 16 (`GATEWAY_DATABASE_URL` as an `afi_app` member, migrations `0001`–`0009`) | pass; provider effects 0 / 1 / 1 |
| `python -m gateway.knowledge.walkthrough` | pass |
| Planner evaluations, `--planner deterministic` / `--planner recorded` | pass; 0 unsafe plans on both sets; development accuracy 1.0 / 1.0, held-out 0.9231 / 0.9231 |
| `python scripts/export_openapi.py` | no drift |
| One `returns.create` for `ord_1001` through `examples/clients/gateway_client.py` (`agent_submit`) | `awaiting_approval` with no provider write; operator approval on `/v1/intents/{id}/approval`; `completed`, effect `verified`, `company-agent-receipt/v1`; `create_return` attempts 1, provider returns 1; replaying the request key gives the same request |
| The same return through the MCP tools (`afi_agent_request`, then `afi_agent_status`; no approval or reconcile tool listed) | same: operator approval over HTTP, `completed`, effect `verified`, 1 provider attempt and 1 provider return |

Both returns ran against the real runtime, not `tests/transports/agent_fixture.py`, and the plan's `planner.id` was `intake-deterministic` (`CompanyAgentPlanner`). The planner asked for no input because the structured outcome was complete.

#### Mapped connectors and analytics (milestone 1 of the onboarding backlog, 2026-11-16)

Backlog: issues labelled `onboarding-backlog` (#77–#99; ndalia/ambassadors#110). This slice adds the `mapped_http` connector kind (`gateway/commerce/mapping.py`; read-only, reviewed mapping of a store's own endpoints), mapping proposals from a catalog sample or OpenAPI document (`gateway/websites/mapping_proposal.py`, `POST /v1/integrations/mapping-proposals`, `scripts/propose_mapping.py`), and `GET /v1/analytics` (`gateway/analytics.py`, computed from intents, events and operations on SQLite and PostgreSQL). `Product.inventory` is now optional (`null` when the store does not report stock). `examples/companies/dew-edit.json` serves `products.search` from the live Dew Edit catalog at `https://ambassadors-mvp.vercel.app/api/v1/catalog`, which is public. Orders need a read credential from Ambassadors (ndalia/ambassadors#110). Mappings load from `GATEWAY_COMPANY_CONFIG`; publishing them through the connection lab is #83.
