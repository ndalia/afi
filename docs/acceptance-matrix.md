# Acceptance matrix

Requirement-to-evidence map for the agent gateway, kept by verification (brief 08). Interfaces, shared-file slots and open decisions are tracked in the [integration log](devin/integration-log.md).

Recorded on 2026-11-13 against `main` at `9a884c2`, Python 3.12.16. A result counts only for the environment it ran in.

## Evidence levels

| Level | Meaning |
| --- | --- |
| **review** | Code read only. Nothing executed. |
| **unit** | Implementation owner's tests in this repo, in process, with the built-in demo provider. |
| **independent-local** | Verification's black-box tests over HTTP (`TestClient` or a subprocess). They assert at the demo provider's own table, and that table shares the gateway's SQLite file. |
| **fake-http** | Separate fake provider process reached over HTTP (brief 01). |
| **postgres** | Actual PostgreSQL ledger (brief 03). |
| **sandbox** | Authorized provider sandbox account (brief 05). |
| **real-client** | Actual MCP or HTTP agent client. |
| **browser** | Console driven in a browser. |
| **human** | Consent, staffing, commercial or launch evidence that only people can supply. |

Results are **pass**, **fail**, **xfail** (known defect, recorded as `expectedFailure` with a finding ID), **blocked** (needs something that does not exist yet) and **not run**. Local evidence never satisfies a fake-http, postgres, sandbox, real-client, browser or human gate.

## Suites

| Suite | Location | Owner (PR) | Tests | Last observed |
| --- | --- | --- | --- | --- |
| Tenant and customer isolation | `tests/isolation/` | 08 ([#5](https://github.com/ndalia/afi/pull/5)) | 16 | pass |
| Cross-process crash recovery | `tests/e2e/test_crash_recovery.py`, `tests/e2e/_crash_child.py` | 08 ([#8](https://github.com/ndalia/afi/pull/8)) | 5 | pass (F-01 fixed in [#21](https://github.com/ndalia/afi/pull/21)) |
| Decision rules, approvals and concurrency | `tests/evaluation/` | 08 ([#13](https://github.com/ndalia/afi/pull/13)) | 12 | pass |
| Company profiles and `/v1/workspace` | `tests/e2e/test_company_profiles.py` | 08 ([#17](https://github.com/ndalia/afi/pull/17), [#23](https://github.com/ndalia/afi/pull/23), this PR) | 32 | pass (F-04 fixed in #27) |
| `http` company through the running gateway, fake provider in its own process | `tests/e2e/test_http_company.py` | 08 (this PR) | 3 | pass |
| Starter and platform unit tests | `tests/test_*.py`, `tests/operations/`, `tests/commerce/` | 00, 01, 07 | 127 | pass |
| Identity contracts | `tests/identity/` | 02 ([#10](https://github.com/ndalia/afi/pull/10), [#24](https://github.com/ndalia/afi/pull/24)) | 58 | pass |
| Durable execution | `tests/recovery/` | 04 ([#15](https://github.com/ndalia/afi/pull/15)) | 64 | pass |
| HTTP connector against the fake provider in its own process | `tests/fake_provider/` | 01 ([#19](https://github.com/ndalia/afi/pull/19)) | 11 | pass |
| PostgreSQL ledger | `tests/persistence/` | 03 ([#18](https://github.com/ndalia/afi/pull/18)) | 62 | skipped: no `GATEWAY_TEST_POSTGRES_DSN` or `postgres` extra |
| Console in a browser | `tests/ui/` | 06 ([#9](https://github.com/ndalia/afi/pull/9), [#20](https://github.com/ndalia/afi/pull/20), [#31](https://github.com/ndalia/afi/pull/31)) | 37 | pass in headless Chromium (Playwright 1.65.2); skipped without Playwright |

On this branch (`main` at `9a884c2` plus this PR) the suite reports `Ran 427 tests … OK (skipped=62)` with Playwright installed; every skip is a PostgreSQL test. Without Playwright the UI tests skip as well. To reproduce, run `python -m unittest discover -s tests -v`.

## PRD functional requirements (PRD §7)

Test names are unittest method names. `gw` is `tests/test_gateway.py`, `bd` is `tests/test_boundaries.py`, `http` is `tests/test_http.py`, `ops` is `tests/operations/`, `iso` is `tests/isolation/`, `cr` is `tests/e2e/test_crash_recovery.py`, `ev` is `tests/evaluation/test_decision_rules.py` and `cp` is `tests/e2e/test_company_profiles.py`.

| ID | Scenario | Owner | Evidence | Test or command | Expected effect | Observed effect | Artifact | Result | Remaining gate |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| CAP 01 | Agent discovers the three capabilities and their inputs | 00 | unit | gw `test_health_and_capability_discovery` | Typed catalog | Catalog returned | main run | pass | Real-client discovery (09) |
| CAP 02 | Unsupported operation or unknown field | 00 | unit | gw `test_unknown_capability_cannot_execute` | Rejected, no record | Rejected | main run | pass | — |
| INT 01 | Equivalent inputs normalize to the same plan and request digest | 00 | unit | http `test_equivalent_default_inputs_replay_the_same_intent` | Same intent | Same intent | main run | pass | Model-assisted planner (10) |
| INT 02 | Missing order or reason | 00 | unit, independent-local | gw `test_missing_business_input_requests_clarification_without_writing`; ev `test_missing_input_asks_for_it_and_never_plans_a_write` | `needs_input`, zero writes | `needs_input`, provider rows unchanged | main run, #13 | pass | Clarification revisions (14) |
| AUTH 01 | Client-supplied customer cannot change authority | 02 | unit | gw `test_client_cannot_supply_identity_or_authority`; http `test_duplicate_credentials_are_rejected_without_selecting_an_identity` | Body ignored or rejected | Rejected | main run | pass | Identity contracts are on `main` (#10) with unit tests only; the HTTP app still authenticates demo keys (02) |
| AUTH 02 | Ownership before reads, replay and cache | 02 | unit, independent-local | gw `test_another_customers_order_is_not_disclosed`; iso `test_cached_read_is_never_served_to_another_customer_or_tenant`, `test_cached_read_rechecks_ownership_after_order_transfer`, all `CrossTenantIsolationTests` | Zero disclosure, same error as a missing ID | Zero disclosure, identical 404 | #5 | pass | Postgres row-level isolation (03, #18) |
| AUTH 03 | Agent cannot list, approve, reconcile or edit policy | 02 | unit, independent-local | gw `test_agent_cannot_read_operator_queue_or_policy`, `test_agent_cannot_self_approve`; iso `test_agent_from_any_tenant_cannot_approve_or_reconcile`; cp `test_agents_and_unauthenticated_callers_cannot_read_the_workspace` | 403 | 403 | #5, #17 | pass | — |
| AUTH 04 | Consent, expiry, audience, scopes, revocation | 02 | unit, independent-local | bd `test_revoked_delegated_scope_is_rechecked_at_execution`; iso `test_revoked_return_scope_blocks_approval_even_though_operator_is_valid`, `test_revoked_agent_cannot_read_its_own_saved_write_receipt` | Revoked grant cannot act or read | Blocked at approval and on saved results | #5 | pass (demo grants only) | Revocation before dispatch is unit-tested in `tests/identity/test_grants.py` (#10), not wired into the app; real delegated grant and consent (02, human) |
| POL 01 | Window and fee limits | 00 | unit, independent-local | gw `test_return_outside_policy_window_is_denied`, `test_cost_constraint_is_enforced`; ev `test_fee_constraint_boundary`, `test_receipt_reports_the_bound_fee_and_currency` | Stable reason, zero writes | Denied at the boundary, receipt shows the bound fee and currency | #13 | pass | Real fee and currency model (human decision, PRD §22) |
| POL 02 | Expected revision on policy edit | 00 | unit | gw `test_policy_uses_optimistic_concurrency` | Stale edit rejected | Rejected | main run | pass | — |
| APR 01 | Approval bound to plan and expiry | 00 | unit, independent-local | gw `test_wrong_approval_hash_cannot_execute`; bd `test_expired_approval_never_executes`; ev `test_altered_plan_hash_is_rejected_without_write`, `test_stale_policy_invalidates_pending_approval`, `test_expired_approval_never_writes` | No write | No provider row | #13 | pass | — |
| APR 02 | Live eligibility rechecked at execution | 00 | unit, independent-local | iso `test_order_transferred_after_planning_blocks_execution`, `test_rebound_customer_blocks_approval_of_plan_made_for_previous_customer`; ev `test_fee_raised_after_approval_request_is_not_charged`; cp `test_approval_is_refused_once_the_company_disables_the_capability` | Change detected before mutation | Refused, zero writes | #5, #13, #17 | pass | — |
| APR 03 | Approver identity audited | 00 | unit | bd `test_operator_denial_records_actor_and_bound_plan` | Actor and time in trace | Recorded | main run | pass | Real operator identity (02) |
| EXE 01 | Dedup by tenant, principal and key | 04 | unit, independent-local | gw `test_idempotency_replays_the_same_intent`, `test_idempotency_key_payload_conflict`; iso `test_same_idempotency_key_in_another_tenant_is_a_separate_request`; ev `test_concurrent_duplicate_submissions_share_one_intent`; cp `test_idempotent_replay_after_a_disable_returns_the_stored_intent_but_a_new_key_is_refused` | One intent, 409 on a changed payload | As expected | #5, #13, #17 | pass | Postgres (03) |
| EXE 02 | Stable downstream operation identity | 04 | unit, independent-local | bd `test_concurrent_approvals_create_one_operation_and_one_effect`; ev `test_overlapping_approvals_for_one_order_write_once`, `test_concurrent_approve_and_deny_settle_on_one_decision` | One provider row | One row | #13 | pass | Provider-side dedup at a real provider (05) |
| EXE 03 | Ambiguous outcome is distinguished | 04 | unit, independent-local | gw `test_timeout_after_write_reconciles_without_repeating_side_effect`; cr `test_crash_after_provider_commit_is_unresolved_then_verified_without_second_write`, `test_crash_before_provider_write_stays_unresolved_and_is_never_retried` | `verification_pending`, no blind retry | As expected across a killed process | #8 | pass | fake-http timeouts (01, #19) |
| EXE 03a | New write for an order whose earlier write is unresolved | 01 | independent-local | cr `test_new_request_for_order_with_unresolved_write_is_not_executed` | Refused with `order_operation_unresolved` | Denied with `order_operation_unresolved`, no approval, zero writes (before #21: planned and written under a new key) | #8 | pass (F-01 fixed in #21) | fake-http provider without a one-return rule (01) |
| VER 01 | Success needs authoritative evidence | 01 | unit | bd `test_malformed_provider_evidence_cannot_be_reported_as_success`, `test_provider_customer_currency_and_operation_key_must_match` | Mismatch is not success | Rejected | main run | pass | Independent provider readback (01, 05) |
| VER 02 | Pending operations reconcile to the original effect | 04 | unit, independent-local | bd `test_committed_write_can_be_reconciled_after_process_restart`; cr `test_evidence_temporarily_unavailable_after_restart_then_recovers` | One total write | One write | #8 | pass | The durable worker is on `main` (#15) with in-process kill tests in `tests/recovery/test_worker_recovery.py` (unit); the HTTP app does not run it yet (04) |
| CACHE 01 | Read cache is isolated and fresh | 15 | unit, independent-local | gw `test_same_read_new_intent_uses_cache`; iso `test_product_cache_is_keyed_by_tenant`, `test_policy_change_evicts_cached_reads` | Hits within scope only | As expected | #5 | pass | Shared cache (15) |
| LIMIT 01 | Caller limit and `Retry-After` | 07 | unit | bd `test_rate_limit_has_retry_after_and_isolated_principals` | 429, then recovery | As expected | main run | pass | — |
| LIMIT 02 | Distributed tenant budgets and quotas | 07 | unit | ops `test_noisy_tenant_exhausts_only_its_own_budget`, `test_in_flight_writes_are_bounded_per_tenant` | No cross-tenant starvation | Holds in one process | main run | pass (single process) | Multi-worker and shared store (07) |
| OBS 01 | Events, decisions and outcome persisted | 07 | unit, independent-local | bd `test_operator_denial_records_actor_and_bound_plan`; iso `test_other_tenant_cannot_see_receipts_plans_or_events` | Inspectable timeline, tenant-scoped | As expected | #5 | pass | Correlated cross-surface trace (07, 14) |
| OBS 02 | Counters reconcile with stored work | 07 | unit | ops `test_metrics_match_stored_records_for_a_mixed_workload` | Dashboard equals the ledger | Metrics match stored records | main run (#16) | pass | Independent counter check by verification |
| OPS 01 | Recover across restart and deployment | 04 | independent-local | cr `test_restart_between_plan_and_approval_executes_once` and the other `cr` cases | No unsafe duplicate | One effect | #8 | pass (local, one process killed) | Worker recovery is unit-tested in `tests/recovery/` (#15); deploy recovery (07), Postgres (03) |
| OPS 02 | Disable a connector or capability | 00 | independent-local | cp `test_disabled_capability_is_hidden_and_refused_before_any_record_or_write`, `test_capability_bound_to_a_disabled_connector_is_hidden_and_refused`, `test_operator_can_still_deny_a_plan_whose_capability_was_disabled`, `test_replayed_approval_after_a_disable_returns_the_recorded_outcome_without_another_write` | New writes stop, investigation continues | 403 `capability_not_enabled`, deny and replay still work | #17 | pass | Live toggle without restart; reconcile after disable is untested |
| PRO 01 | Protocol adapter conformance | 09 | `gateway/transports/mcp.py` | `tests/transports/` | SDK client + ASGI and independent gateway/provider processes | Local MCP | — | partial | Streamable HTTP typed tools implemented; production OAuth and A2A remain unverified/unimplemented |
| OPT 01 | Proposed change evaluated before publication | 16 | — | — | Gated publication | — | — | blocked | No optimizer on `main` |

## Company profiles (brief 00 extension, merged in [#14](https://github.com/ndalia/afi/pull/14))

| ID | Scenario | Evidence | Test (`cp`) | Result | Remaining gate |
| --- | --- | --- | --- | --- | --- |
| CP 01 | A connector kind with no implementation refuses startup, even when its credential is set; an `http` connector without the write and lookup guarantees refuses too | independent-local (subprocess) | `test_connector_kind_with_no_implementation_refuses_startup_even_with_its_credential_set`, `test_http_connector_without_the_required_guarantees_refuses_startup`, `test_one_unimplemented_company_refuses_the_whole_gateway` | pass (re-run on `9a884c2`; `gateway/app.py` now registers `http`, so the unimplemented case uses `shopify`) | None locally |
| CP 02 | No fallback to demo for a non-mock profile or a missing profile source | independent-local (subprocess) | `test_non_mock_profile_cannot_bind_the_demo_connector`, `test_missing_or_empty_profile_source_refuses_instead_of_using_demo_profiles`, `test_production_mode_still_refuses_with_a_valid_mock_profile` | pass | — |
| CP 03 | `/v1/workspace` and every other route leak no settings, URLs, refs or secrets | independent-local | `test_workspace_carries_no_settings_urls_or_credential_refs`, `test_no_other_route_echoes_profile_settings` | pass | — |
| CP 04 | Inline secrets are rejected, including compound names and URL userinfo, and are never echoed (F-02, F-03 fixed in #14) | independent-local | `InlineSecretTests`, `test_rejected_inline_secret_is_not_echoed_in_startup_error` | pass | — |
| CP 05 | Invalid, stray or shadowed bindings refuse startup | independent-local (subprocess) | `test_every_explicit_binding_must_name_a_connector_with_that_role`, `test_capability_binding_to_an_unknown_connector_refuses_startup`, `test_capability_binding_for_a_capability_that_is_not_enabled_refuses_startup` | pass | — |
| CP 06 | Capability whose connector is missing its credential (unset, unrelated or empty) is unavailable, unbound and reported without naming the credential (F-04 fixed in #27); with the credential set, the same company runs a verified return on its own system | independent-local (registry, real `http_factory`) and fake-http (running gateway, fake provider in its own process, effects read from the provider's admin API) | `MissingCredentialTests`; `tests/e2e/test_http_company.py` | pass | Provider sandbox (05) |

## Website and integration scenarios (brief 08, `docs/website-integrations.md` §9)

None of `/v1/websites`, `/v1/connections` or `/v1/lab/*` exist on `main` yet, and the fixture set in brief 08 needs 11's and 12's fixtures. 01's fake provider is on `main` (#19) and its owner's cross-process tests (`tests/fake_provider/`) pass, but no verification suite drives it yet.

| Area | Owner | Evidence needed | Result | Remaining gate |
| --- | --- | --- | --- | --- |
| Public website inspection (supported, unknown, inaccessible, supplied metadata) | 11 | fake-http website fixtures | blocked | Discovery service (11) |
| Destination validation (private, loopback, link-local, embedded credentials, redirects, DNS change) | 11, 07 | fake-http | blocked | Egress checks (11, 07). Embedded URL credentials in profiles are covered by CP 04 |
| Bounded inspection (slow, huge, redirect loop, scheme, malformed) | 11 | fake-http | blocked | 11 |
| Account authorization (consent, deny, expired state, wrong store, revoked) | 02, 05 | sandbox, human | blocked | Single-use OAuth state is unit-tested (`tests/identity/test_oauth_state.py`, #24), but no connect flow exists (02, 05); consent (human) |
| Capability readiness (missing scope, read-only, no verifier, unsupported op) | 12, 00 | fake-http | blocked | Connection Lab (12). Disabled-connector readiness is covered by OPS 02 |
| Authorized read (customer A, forbidden B, cross-tenant, cache and replay) | 02, 15 | independent-local now, sandbox later | pass (local) / blocked (sandbox) | Provider-backed read (05) |
| Dry run (eligible, missing fields, expired, zero fee, currency conflict) | 00 | independent-local | pass (local) | Repeat against fake-http (01) |
| Write and verify with independent readback | 01, 05 | fake-http, sandbox | not run (independent) | Owner's fake-http tests pass (`tests/fake_provider/`); no independent suite against it yet; sandbox (05) |
| Duplicate handling (same key, changed payload, concurrent) | 04 | independent-local | pass (local) | Provider-side dedup (05) |
| Ambiguous write (timeout, commit then timeout, verifier outage) | 04 | independent-local | pass | Owner's fake-http fault tests pass (`tests/fake_provider/`); no independent fake-http run |
| Restart and deployment | 04, 07 | independent-local | pass (one process) | Worker and API split (04), Postgres (03) |
| Revocation and change (grant revoked, connection disabled, policy changed, approval expired) | 02, 00 | independent-local | pass (local) | Connection disable API (12) |
| User interface (connect flow, progress, missing input, health, network loss, roles) | 06 | browser (owner's suite, run by verification) | pass (24, headless Chromium): empty and unreachable states, untrusted text, approvals, lost responses, policy conflicts, per-tab operator sign-in, keyboard and narrow viewports | Connect flow and progress need the connections API (12) |
| Reports and telemetry (redacted stages, versions, IDs) | 12, 07 | fake-http | blocked | Lab reports (12) |

## Reliability targets (PRD §18)

| Target | Result | Note |
| --- | --- | --- |
| Duplicate prevention | pass (local) | Concurrent, restarted and timeout paths in #8 and #13 |
| Isolation | pass (local) | Cache, lists, errors, events, approvals and receipts in #5 |
| Availability, gateway overhead, intent acceptance, fulfilment, triage | not run | No published workload or target environment. No performance claim is made |

## Six-pillar company agent through MCP (brief 08)

| Pillar | Owner | Result | Remaining gate |
| --- | --- | --- | --- |
| Intent engine | 14, 10 | partial | MCP now exposes the typed deterministic service with SDK interoperability tests; model-assisted planning and the full company-agent runtime remain unimplemented |
| Business knowledge | 13 | blocked | No knowledge service (13) |
| Trust and execution | 02, 03, 04, 01 | partial: local pass for the starter boundary; the HTTP connector (#19) passes through the running gateway against the fake provider (CP 06); identity contracts (#10) and the outbox worker (#15, PostgreSQL mode only) pass their owners' tests | Identity wiring, real client, Postgres, provider sandbox |
| Observability | 07, 06 | partial: request-ID logs on `main` | Cross-surface journey and cost accounting (07) |
| Caching and routing | 15 | partial: local read-cache isolation | Route selection and write pinning (15) |
| Optimization | 16 | blocked | No optimizer (16) |

The eight-step full-platform scenario and demonstrations A to D in brief 08 are **not run**. Each needs the website fixtures, a fake or sandbox provider, a real client and the console.

## Release checks

| Check | Command | Result |
| --- | --- | --- |
| Unit and verification suites | `python -m unittest discover -s tests -v` | pass (427, 62 skipped: no PostgreSQL DSN or `postgres` extra) |
| OpenAPI drift | `python scripts/export_openapi.py && git diff --exit-code docs/openapi.json` | pass, no diff |
| Package install | `python -m pip install -e .` in a fresh venv | pass; `gateway/static` ships `app.js`, `demo.js`, `index.html`, `styles.css` |
| UI tests | `pip install -r tests/ui/requirements.txt && python -m playwright install chromium && python -m unittest discover -s tests/ui -t tests -v` | pass (37) |
| Postgres integration | `GATEWAY_TEST_POSTGRES_DSN=… python -m unittest discover -s tests/persistence -t tests` | not run by verification: #18 is on `main`, its tests skip locally without a disposable server |
| Secrets and private data in reports and logs | Covered for profiles (CP 03, CP 04) and access logs (`ops` observability) | partial; no Lab reports exist |
| Environment separation | `bd test_non_demo_mode_refuses_startup`, CP 02 | pass |
| Load and concurrency targets | — | not run: no documented workload |
| Runbooks | `docs/runbooks/` (#16) | present; not rehearsed: no staging environment |

## Human evidence gates

These stay open until people supply them. Verification does not decide them.

- Merchant and provider account, and authorized sandbox access (PRD §22).
- Delegated authorization provider and customer consent.
- First write operation, fee and currency model, verifier source of truth, retry horizon.
- Operator staffing, escalation and on-call owner.
- Commercial validation: a paying pilot merchant and a consenting agent partner (PRD §20).
- Live launch approval.

## Findings

| ID | Finding | Owner | Status |
| --- | --- | --- | --- |
| F-01 | After a crash leaves a write unresolved, a new request for the same order is planned and written under a new key | 01 (engine), reviewed by 04 | Fixed in #21, now a passing test in #8 |
| F-02 | Secrets under unflagged or compound key names, and URLs with `user:pw@`, passed profile validation | 00 | Fixed in #14, now a passing test on `main` (#17) |
| F-03 | A rejected inline secret was echoed in the startup error | 00 | Fixed in #14, now a passing test on `main` (#17) |
| F-04 | The company profile counted an empty credential as configured, so `/v1/workspace` and the capability list advertised what the registry would not bind | 00 | Fixed in [#27](https://github.com/ndalia/afi/pull/27); `test_empty_credential_is_reported_missing_by_the_profile_as_well_as_the_registry` failed before it and passes now |

## Configured identity and public website increment

| Area | Implemented evidence | Remaining gate |
| --- | --- | --- |
| OIDC login | Authlib code+PKCE, signed fake issuer, nonce/audience/expiry, browser-bound state, secure session/CSRF tests | Real existing provider/client/HTTPS callback configuration and actual login |
| Customer delegation | Explicit scopes/resources/expiry, one-time hashed key, renewal/revocation, engine+worker checks, actual PostgreSQL tests | Verified real customer-to-business account mapping and consent review |
| Least privilege | Owner-only account/client provisioning; application role denied self-escalation | Deployment secret custody and offboarding synchronization |
| Public website | Bounded public TLS inspection, independent fixture tests, real homepage UI read | Private provider authorization; public hints do not satisfy it |
| Complete test action | Configured non-demo app + PostgreSQL + independent HTTP provider, approved verified effect, revoked-before-dispatch zero effects | Real merchant sandbox and operation-specific readback |

This increment does not claim production OAuth/MCP discovery compliance, a live merchant transaction, or actual-provider login evidence.
