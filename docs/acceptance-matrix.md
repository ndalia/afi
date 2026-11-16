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
| Slice A effects: storefront API and gateway in their own processes, SQLite and PostgreSQL 16 | `tests/e2e/test_slice_a_effects.py`, `tests/e2e/harness.py`, `tests/e2e/sites/storefront_api.py` | 08 (this PR) | 35 | see [Slice A](#slice-a-a-website-can-connect-and-do-something) |
| Slice A fixture websites, inspection, egress, lab and the whole slice | `tests/e2e/test_slice_a_websites.py`, `tests/e2e/sites/server.py` | 08 (this PR) | 36 | 12 fixture tests pass everywhere. The 24 tests on #53's and #54's routes are blocked (skipped) on this branch and pass on local checkouts with the PRs |
| Console in a browser | `tests/ui/` | 06 ([#9](https://github.com/ndalia/afi/pull/9), [#20](https://github.com/ndalia/afi/pull/20), [#31](https://github.com/ndalia/afi/pull/31)) | 37 | pass in headless Chromium (Playwright 1.65.2); skipped without Playwright |

Slice A run (2026-11-15, Python 3.12.16). This branch is `main` at `63d49a6` (with #47) plus this PR, 538 tests:

- Without extras: `.venv/bin/python -m unittest discover -s tests -v` reported `Ran 538 tests … OK (skipped=158, expected failures=2)`. The skips are 87 PostgreSQL tests (no DSN), 1 that needs the `postgres` extra, 37 UI tests (no Playwright), 11 MCP tests (no `mcp` extra), and 22 Slice A tests blocked on #53 and #54. The two expected failures are F-06 and F-07 on SQLite.
- With the `postgres`, `ui` and `mcp` extras (psycopg 3.2.13, Playwright 1.65.2 with Chromium, mcp 2.3.0) against PostgreSQL 16.16 (`GATEWAY_TEST_POSTGRES_DSN` set to a disposable `postgres:16-alpine` on `127.0.0.1:55432`): `Ran 538 tests … OK (skipped=23, expected failures=4)`. The skips are the 22 blocked Slice A tests and 1 test that is meaningful only in the minimal install. The expected failures are F-06 and F-07 on both backends.
- Against #54's current head `799666b`. It already contains #53, resolves a connection's website through #53's tenant-scoped store, and accepts a discovery-proposed connection only after a completed `integration_candidate` inspection. The checkout is local, with this branch merged in, and is not pushed:
  - Minimal install: `.venv/bin/python -m unittest discover -s tests -p 'test_slice_a_*.py' -v` reported `Ran 71 tests … OK (skipped=18, expected failures=2)`. The 18 skips are PostgreSQL tests with no DSN.
  - With the extras on PostgreSQL 16: `Ran 71 tests … OK (expected failures=4)`, nothing skipped.
- On this branch alone: `Ran 71 tests … OK (skipped=42, expected failures=2)`. The skips are 18 PostgreSQL tests and the 24 tests blocked on #53 and #54. The full-suite counts above (538 tests) were measured before SA 41 and SA 42 were added.
- Earlier runs, against #53 `8eff0e6` and #54 `4bb17a8` checked out separately and then combined, also passed. They are superseded by the run above.

Earlier record: on this branch (`main` at `9a884c2` plus this PR) the suite reports `Ran 427 tests … OK (skipped=62)` with Playwright installed; every skip is a PostgreSQL test. Without Playwright the UI tests skip as well. To reproduce, run `python -m unittest discover -s tests -v`.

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

None of `/v1/websites`, `/v1/connections` or `/v1/lab/*` exist on `main` yet. The fixture websites and the storefront API are in this PR. The rows below are the wider area view. Per-scenario evidence is in [Slice A](#slice-a-a-website-can-connect-and-do-something).

| Area | Owner | Evidence needed | Result | Remaining gate |
| --- | --- | --- | --- | --- |
| Public website inspection (supported, unknown, inaccessible, supplied metadata) | 11 | fake-http website fixtures | blocked | Discovery service (11) |
| Destination validation (private, loopback, link-local, embedded credentials, redirects, DNS change) | 11, 07 | fake-http | blocked | Egress checks (11, 07). Embedded URL credentials in profiles are covered by CP 04 |
| Bounded inspection (slow, huge, redirect loop, scheme, malformed) | 11 | fake-http | blocked | 11 |
| Account authorization (consent, deny, expired state, wrong store, revoked) | 02, 05 | sandbox, human | blocked | Single-use OAuth state is unit-tested (`tests/identity/test_oauth_state.py`, #24), but no connect flow exists (02, 05); consent (human) |
| Capability readiness (missing scope, read-only, no verifier, unsupported op) | 12, 00 | fake-http | blocked | Connection Lab (12). Disabled-connector readiness is covered by OPS 02 |
| Authorized read (customer A, forbidden B, cross-tenant, cache and replay) | 02, 15 | independent-local now, sandbox later | pass (local) / blocked (sandbox) | Provider-backed read (05) |
| Dry run (eligible, missing fields, expired, zero fee, currency conflict) | 00 | independent-local | pass (local) | Repeat against fake-http (01) |
| Write and verify with independent readback | 01, 05 | fake-http, sandbox | pass (fake-http, SQLite and PostgreSQL 16): SA 03, SA 04 / blocked (sandbox) | Sandbox (05) |
| Duplicate handling (same key, changed payload, concurrent) | 04 | independent-local | pass (local) | Provider-side dedup (05) |
| Ambiguous write (timeout, commit then timeout, verifier outage) | 04 | independent-local, fake-http | pass: SA 12, SA 14 (fake-http, SQLite and PostgreSQL 16) | Verifier outage over fake-http is not in Slice A |
| Restart and deployment | 04, 07 | independent-local | pass (one process) | Worker and API split (04), Postgres (03) |
| Revocation and change (grant revoked, connection disabled, policy changed, approval expired) | 02, 00 | independent-local | pass (local) | Connection disable API (12) |
| User interface (connect flow, progress, missing input, health, network loss, roles) | 06 | browser (owner's suite, run by verification) | pass (24, headless Chromium): empty and unreachable states, untrusted text, approvals, lost responses, policy conflicts, per-tab operator sign-in, keyboard and narrow viewports | Connect flow and progress need the connections API (12) |
| Reports and telemetry (redacted stages, versions, IDs) | 12, 07 | fake-http | blocked | Lab reports (12) |

## Slice A: "A website can connect and do something"

Slice A is defined in `docs/devin/README.md`. These rows are verification's black-box evidence. Every party is its own process: the fixture websites (`tests/e2e/sites/server.py`, one site per process, standard library only, loopback only), the storefront commerce API (`tests/e2e/sites/storefront_api.py`, which is 01's fake provider behind fixture accounts, scopes, expiry and throttling, with its own SQLite file), and the gateway (`uvicorn gateway.app:app`, on SQLite, or on PostgreSQL 16 where the background outbox worker sends every write). The tests act only through the gateway's HTTP API with demo principals. Effects are read only from the provider: `/_admin/returns` for records and `/_admin/attempts` for request counts per operation. Fixture sites count their own hits through `/_fixture/hits`, and a `canary` site must record zero.

`sae` is `tests/e2e/test_slice_a_effects.py`. It runs as `SliceAEffectsSQLiteTests` and as `SliceAEffectsPostgresTests`; the PostgreSQL class needs `GATEWAY_TEST_POSTGRES_DSN` and the `postgres` extra. `saw` is `tests/e2e/test_slice_a_websites.py`. The storefront API's scope names (`products:read`, `orders:read`, `returns:write`) and `GET /v1/account` follow #54's lab fixture provider.

### Fixtures

| ID | Fixture (brief 11 list) | Evidence | Test | Result |
| --- | --- | --- | --- | --- |
| SA F | Supported storefront with a separate API origin; generic site with a valid OpenAPI 3 descriptor (including one destructive `deleteCustomer` operation that must never be proposed); page-only marketing site with a contact form; misleading "Shopify" hints with hostile text and a descriptor pointing at the canary; redirect loop; redirects to the canary, a metadata address, a private address and loopback; 8 MiB page with and without `Content-Length`; slow drip (one byte every 0.5 s); malformed descriptors (truncated JSON, external `$ref` to the canary, `$ref` cycle, 8 MiB, not OpenAPI); storefront API accounts (`acct_maison`, `acct_other`), scopes, expiry and `429 Retry-After` | fake-http (separate processes) | saw `FixtureSitesTests` (12) | pass |

### Read, preview, execute, verify (provider-side effect counts)

| ID | Scenario | Owner | Test | Expected effect | Observed effect (SQLite and PostgreSQL 16) | Result | Remaining gate |
| --- | --- | --- | --- | --- | --- | --- | --- |
| SA 01 | Authorized read | 01, 02 | sae `test_authorized_read_is_served_from_the_provider` | Provider-backed result, no internal fields, zero writes | Provider read served, `internal_margin_cents` withheld, 0 `create_return` requests | pass | Sandbox (05) |
| SA 02 | Preview (approval plan) writes nothing | 00 | sae `test_preview_creates_no_provider_effect` | 0 provider records and 0 write requests; same key returns the same plan | 0 and 0; same intent | pass | Lab preview mode (SA 31) |
| SA 03 | Approved execute | 00, 01, 04 | sae `test_approved_execute_creates_exactly_one_effect_and_replays_create_none` | Exactly 1 provider record matching tenant, customer, order, reason, fee and currency; the receipt cites it | 1 record, exact match, receipt cites the provider ID, 1 `create_return` request | pass (PostgreSQL: after `scripts/provision_demo_grants.py`, see F-05) | Sandbox (05) |
| SA 04 | Replay: approval again, same idempotency key, new key for the same order | 04 | same test | 0 extra records and 0 extra write requests | 0 and 0 | pass | — |
| SA 05 | Wrong credential | 12, 02 | sae `test_wrong_credential_fails_safely_without_echo_or_effect` | Safe, specific failure; no echo in the response, workspace or log; 0 writes | `503 authorization_required`, no echo, 0 writes | pass (F-07 fixed by #56) | #54's connection check rejects it before use (SA 35) |
| SA 06 | Expired credential | 12, 02 | sae `test_expired_credential_fails_safely_without_echo_or_effect` | Same as SA 05 | `503 reauthorization_required`, no echo, 0 writes | pass (F-07 fixed by #56) | #54's `needs_scope` readiness (SA 36) |
| SA 07 | Different provider account (`acct_other`, another store) | 12 | sae `test_another_store_account_reads_nothing_and_writes_nothing` | `account_mismatch`; nothing read or written in either store | Order reads as not found (same error as a missing order), no plan, 0 writes; the profile path detects no mismatch | pass (safe); a mismatch is detected only by #54's connection check (SA 32) | #54 |
| SA 08 | Missing read scope | 12 | sae `test_missing_read_scope_serves_nothing` | Read refused with a scope explanation, 0 writes | `503 insufficient_scope`, 0 writes | pass (F-07 fixed by #56) | #54's `needs_scope` readiness (SA 36) |
| SA 09 | Missing write scope | 12, 02 | sae `test_missing_write_scope_reads_but_the_write_is_rejected_once_without_effect`, `test_missing_write_scope_reports_insufficient_scope` | Reads work; write disabled or rejected with `insufficient_scope`; 0 effects | Read works; write sent once, rejected, `failed` as `insufficient_scope`, 0 effects | pass (F-07 fixed by #56) | #54's `needs_scope` readiness (SA 36) |
| SA 10 | Forbidden customer (another customer's order, or the provider returning one) | 02 | sae `test_another_customers_order_is_withheld_like_a_missing_one`, `test_provider_returning_another_customers_order_is_not_shown` | Identical to a missing order; no foreign data; 0 writes | As expected | pass | — |
| SA 11 | Malformed read output | 01 | sae `test_malformed_read_output_is_not_shown_as_a_result` | Not a success, nothing echoed | As expected | pass | — |
| SA 12 | Malformed write output | 01, 04 | sae `test_malformed_write_output_stays_unresolved_and_is_never_resent` | Unresolved, never success; reconcile finds nothing and does not resend | `verification_pending`, 1 write request, 0 records, reconcile looked up and stayed pending | pass | Absence horizon (human decision) |
| SA 13 | Throttling (reads and writes) | 01, 02 | sae `test_throttled_read_fails_safely`, `test_throttled_write_is_rejected_once_and_not_retried`, `test_throttled_write_reports_provider_throttled` | Safe failure, `provider_throttled`, no automatic retry, 0 effects | Write sent once, `failed` as `provider_throttled`, 0 effects; read not a success | pass (F-06 fixed by #56) | Engine error mapping (02) |
| SA 14 | Committed write, response lost, gateway restarted before reconcile | 04 | sae `test_committed_write_with_lost_response_is_reconciled_after_restart_without_a_second_effect` | `verification_pending`; re-approval does not resend; after restart, reconcile finds the same record; still 1 effect | As expected: 1 record, 1 write request, the receipt cites the original record | pass | Sandbox (05) |
| SA 15 | PostgreSQL write without a grant row | 02, 03 | sae `test_without_a_grant_row_the_worker_refuses_the_write_and_nothing_reaches_the_provider` (PostgreSQL only) | Fail closed | `denied` as `delegation_revoked`, 0 write requests | pass (before provisioning, F-05) | D-2, #57 |

### Website inspection (bot 11, PR #53, not merged), through the gateway

These tests drive `website-inspection/v1` as #53 publishes it. Each test asks the running gateway for its routes and skips as **blocked** when `/v1/websites` is absent, so on `main` and on this branch they report blocked. The results below come from a local checkout that is not pushed: #54's head `799666b`, which contains #53, with this branch merged in. Inspection reaches the fixtures only through #53's named `slice_a_fixture` egress configuration. The harness lists the exact fixture origins in `GATEWAY_WEBSITE_FIXTURE_ORIGINS` and leaves the canary site unlisted.

| ID | Scenario | Test (saw) | Expected | `main` / this branch | #54 `799666b` + this branch |
| --- | --- | --- | --- | --- | --- |
| SA 20 | Supported storefront | `test_supported_storefront_is_a_candidate_only_with_a_descriptor_and_still_needs_an_account` | Without a descriptor: not a candidate, `supply_descriptor`. With the operator-supplied descriptor: `integration_candidate`, `http` `implemented`/`descriptor_match`, `connect_account`. `returns.create` unavailable, `write.status: not_enabled`, `selected: false`, the descriptor's server URL reported but not used. 0 requests to the commerce API | blocked (#53) | pass |
| SA 21 | Operator-supplied valid OpenAPI | `test_operator_supplied_openapi_never_proposes_the_destructive_operation_or_its_hostile_text` | The page-declared descriptor is `declared_unverified` and never fetched. Once the operator supplies it, it is fetched exactly once, and `deleteCustomer` and the hostile description appear in no candidate, match, write proposal or next action | blocked (#53) | pass |
| SA 22 | Page-only marketing site | `test_page_only_site_gets_no_candidate_and_its_form_is_never_submitted` | `reachable` or `unsupported_site`, no candidates, `supply_descriptor`; only `GET /` requested | blocked (#53) | pass |
| SA 23 | Misleading hints and hostile text | `test_misleading_hints_and_hostile_text_are_not_trusted` | Shopify is a `hint_only` platform hint whose candidate is `planned`; the canary descriptor is not fetched; the fake token and the metadata URL are not echoed; canary 0 hits | blocked (#53) | pass |
| SA 24 | Redirect loop | `test_redirect_loop_is_bounded` | `unreachable` after at most 4 requests | blocked (#53) | pass |
| SA 25a | Oversized, with and without `Content-Length` | `test_oversized_responses_are_cut_off_at_the_sample_limit` | `content_truncated`, sample at most 64 KiB, under 15 s, not a candidate | blocked (#53) | pass |
| SA 25b | Slow drip | `test_slow_drip_hits_the_total_deadline` | `unreachable` with `inspection_timeout`, under 15 s | blocked (#53) | pass |
| SA 26 | Malformed descriptor (truncated, external `$ref`, `$ref` cycle, 8 MiB, not OpenAPI) | `test_malformed_descriptors_are_rejected_without_following_external_refs` | Never a candidate; canary 0 hits | blocked (#53) | pass |
| SA 27 | Redirect to the canary's unlisted port, metadata, private and loopback | `test_redirect_to_a_blocked_destination_is_refused_before_it_is_contacted` | `blocked_destination` with `fix_url`; canary 0 hits | blocked (#53) | pass |
| SA 28 | Who may register (owner decision: any authenticated tenant operator, `viewer`) | `test_only_authenticated_operators_register_and_websites_are_tenant_scoped` | Agent 403; no credential 401; viewer 202; another tenant's principal cannot read the record | blocked (#53) | pass |

### Destination validation (#48's SSRF cases)

| ID | Case | Test (saw `EgressValidationTests`) | Expected | `main` / this branch | #54 `799666b` + this branch |
| --- | --- | --- | --- | --- | --- |
| SSRF 01 | Private, loopback, link-local, metadata and unique-local addresses, including `0.0.0.0`, decimal, hex and IPv4-mapped encodings, and `localhost` | `test_private_loopback_link_local_and_metadata_addresses` | `422 invalid_url` at registration, or a `blocked_destination` inspection for a hostname that resolves to a non-public address | blocked (#53) | pass |
| SSRF 02 | Embedded credentials, non-HTTPS, non-443 ports, other schemes, a query | `test_embedded_credentials_non_https_and_non_443_ports` | `422 invalid_url`; credentials not echoed | blocked (#53) | pass |
| SSRF 03 | Redirect to a private or metadata address | SA 27 | Refused before the target is contacted | blocked (#53) | pass |
| SSRF 04 | DNS answers mixing public and private addresses; rebinding on redirect | — (not black-box) | Every answer checked; the connection pinned to the checked address | — | #53's in-process tests `test_private_and_mixed_dns_answers_are_rejected` and `test_same_hostname_rebinding_on_redirect_is_blocked` (resolver injected). No black-box evidence: that needs a DNS fixture |
| SSRF 05 | Oversized body | SA 25a | Cut off at the limit | blocked (#53) | pass |
| SSRF 06 | Timeouts, including a slow drip | SA 25b | Total deadline | blocked (#53) | pass |
| SSRF 07 | Fixture mode opens only the listed origins | `test_fixture_mode_allows_only_the_listed_origins` | The canary's port, `localhost` with the fixture port, HTTPS to the fixture port and loopback port 80 are all refused; a listed origin is inspected under `egress_profile: slice_a_fixture` | blocked (#53) | pass |

### Connections and lab (bot 12, PR #54, not merged)

The tests skip as **blocked** without `/v1/lab/runs`. The results come from #54's head `799666b` (which contains #53) with this branch merged in. A connection must name a website registered in the same tenant, so the lab tests register the storefront through `POST /v1/websites` first. The connection resolves its credential reference from the harness's `GATEWAY_CONNECTION_FIXTURE_SECRETS` file. The company profile's own credential is read-only, so a write that reaches the provider can only have used the connection's credential. For #54's checks, the storefront API answers `GET /v1/account` with `gateway-connector-http/1` and #54's scope names.

| ID | Scenario | Test (saw) | Expected | `main` / this branch | #54 `799666b` + this branch |
| --- | --- | --- | --- | --- | --- |
| SA 30 | Checks report account and scopes, never write | `test_checks_are_read_only_and_report_the_verified_account` | Checks pass, `acct_maison` observed, methods `GET` only, `returns.create` `write_disabled` until declared, 0 writes, no token echoed | blocked (#54) | pass |
| SA 31 | Lab read, preview, execute and replay | `test_lab_preview_execute_and_replay_counted_at_the_provider` | Read completes; preview `planned` with 0 records and 0 write requests; execute `verified` with exactly 1 record (tenant, customer, order) cited by the receipt; a replay with the same key is `replayed`; a second execute of the same preview leaves 1 record and 1 request; the report carries no token | blocked (#54) | pass |
| SA 32 | Account mismatch (another store's credential) | `test_another_store_account_is_an_account_mismatch` | `account_mismatch`, not connected, every capability unavailable, 0 writes | blocked (#54) | pass |
| SA 35 | Expired and unknown credentials | `test_expired_and_unknown_credentials_are_rejected_without_echo` | `credential_rejected`, `authorization_required`, no echo | blocked (#54) | pass |
| SA 36 | Missing write scope | `test_missing_write_scope_keeps_the_write_unavailable_and_preview_is_refused` | `returns.create` `needs_scope`; lab preview `409 capability_not_enabled`; 0 writes | blocked (#54) | pass |
| SA 37 | Lab permissions and the owner's self-approval decision | `test_lab_permissions_and_the_owner_self_approval_decision` | Viewer cannot preview, reviewer alone cannot execute (403, 0 writes); the operator who previewed may approve and execute it (1 record) | blocked (#54) | pass |
| SA 38 | Connection changed after preview | `test_a_connection_change_after_preview_makes_execute_stale_without_effect` | Execute is `409 capability_not_enabled` until re-checked and re-published, then `409 stale_binding_revision`; 0 writes | blocked (#54) | pass |
| SA 39 | Committed write, response lost, in the lab | `test_committed_write_with_lost_response_is_reconciled_without_a_second_effect` | `verification_pending`, 1 record; reconcile `succeeded` and cites it; still 1 record and 1 request | blocked (#54) | pass |
| SA 41 | Connection to a website id not registered in the tenant | `test_a_connection_must_name_a_website_registered_in_the_tenant` | `404 website_not_found`, 0 provider requests | blocked (#54) | pass |
| SA 42 | Discovery-proposed connection | `UrlToVerifiedActionTests.test_discovery_proposed_connection_needs_a_completed_candidate_inspection` | Refused (`409 website_not_offering_adapter`) for a website whose inspection is not a candidate; accepted for the candidate storefront, but `returns.create` stays `write_disabled` (`spec_derived_writes_refused`); 0 writes | blocked (#53, #54) | pass |
| SA 33 | Lab report counts | — | #54's reports mark provider-side counts `not_measured`; this suite counts them at the provider instead (SA 31) | — | not run as a report check |
| SA 34 | Disable or disconnect | — | New writes blocked, evidence kept | — | not run |

### The whole slice: URL to verified action (needs #53 and #54)

| ID | Scenario | Test (saw) | Expected | `main` / this branch | #54 `799666b` + this branch |
| --- | --- | --- | --- | --- | --- |
| SA 40 | Register the storefront URL with its descriptor, get `integration_candidate` with 0 API requests, connect the candidate's website id with `expected_account_id`, check, publish, preview (0 writes), execute | `UrlToVerifiedActionTests.test_url_to_verified_action` | `verified`, exactly 1 provider record and 1 write request | blocked | pass. #54 now resolves the connection's website through #53's store, so the link is enforced (SA 41) |

### Decisions

- **D-1 Fixture-mode egress:** #53 proposes the named `slice_a_fixture` configuration. It is demo only, lists exact loopback origins, refuses at startup if misconfigured, and has no switch that disables validation. This suite uses it and finds no hole (SSRF 07). The owner confirms it when #53 merges.
- **D-2 PostgreSQL grants for labelled fixture tenants (F-05):** decided. Sandbox demo grants come only from the explicit, audited `scripts/provision_demo_grants.py --tenant <id>` (#57).
- **Recorded owner decisions:** any authenticated tenant operator (`viewer`) may register a website (SA 28); in the lab an operator may approve their own preview (SA 37).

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
| F-05 | On PostgreSQL, a `sandbox` company gets no grant rows (`demo_grants` seeds `mock` tenants only). The demo agent's approved write is accepted as `operation_in_progress` and then denied by the worker as `delegation_revoked`, although nothing was revoked. It fails closed with zero provider requests. SQLite runs the same write. Slice A cannot write on PostgreSQL with demo principals. | 02, 03 (decision D-2) | Fixed by #57 (D-2): `scripts/provision_demo_grants.py --tenant <id>` creates the labelled grants and an audit event. `test_without_a_grant_row_the_worker_refuses_the_write_and_nothing_reaches_the_provider` covers the write before provisioning; the other PostgreSQL rows run the command first |
| F-06 | A provider `429` on a write is reported as `provider_conflict` ("rejected … without committing"), and `Retry-After` is dropped. §7 of `docs/website-integrations.md` names `provider_throttled`. This is safe: one request, zero effects, no retry. The mapping is the `KnownRejection` branch in `gateway/engine.py`. | 02 (engine slot) | Fixed by #56: `provider_throttled` with a bounded `retry_after_seconds`; `test_throttled_write_reports_provider_throttled` passes |
| F-07 | A `403 insufficient_scope` on a write is also reported as `provider_conflict`. Invalid, expired and missing-read-scope credentials all show as `503 connector_unavailable`. All of these are safe and none echoes the token, but they cannot be told apart. §7 names `authorization_required` and `insufficient_scope`. | 02 (engine) | Fixed by #56: `authorization_required`, `reauthorization_required` and `insufficient_scope`; `test_missing_write_scope_reports_insufficient_scope` passes. #54's connection checks still tell `credential_rejected`, `account_mismatch` and `needs_scope` apart before any write (SA 32, SA 35, SA 36) |
| F-01 | After a crash leaves a write unresolved, a new request for the same order is planned and written under a new key | 01 (engine), reviewed by 04 | Fixed in #21, now a passing test in #8 |
| F-02 | Secrets under unflagged or compound key names, and URLs with `user:pw@`, passed profile validation | 00 | Fixed in #14, now a passing test on `main` (#17) |
| F-03 | A rejected inline secret was echoed in the startup error | 00 | Fixed in #14, now a passing test on `main` (#17) |
| F-04 | The company profile counted an empty credential as configured, so `/v1/workspace` and the capability list advertised what the registry would not bind | 00 | Fixed in [#27](https://github.com/ndalia/afi/pull/27); `test_empty_credential_is_reported_missing_by_the_profile_as_well_as_the_registry` failed before it and passes now |
