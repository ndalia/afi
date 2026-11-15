# Verification report

## Live public Allbirds catalog — 2026-11-15

On `codex/afi-public-allbirds-read`, the full regression suite passed: **561 tests, 524 passed, 37 skipped**. Unit tests inject public-response payloads; no live website is contacted by the default suite. They cover fixed-source request restrictions, no cookies/auth/redirects, public DNS/TLS pinning, response limits, malformed data, currency/decimal-price validation, nullable unpublished inventory, role/credential refusal, private-capability profile rejection, mocked source failure and database cleanup. Local route tests verify authentication, CSRF, arbitrary-input refusal and the30-second live-test cooldown.

The real browser test signed the operator into local Keycloak and ran **Test Allbirds public catalog**. All three public checks passed: the MCP request returned five live products from the public US storefront; a distinct second intent returned a cached receipt with zero additional network reads; private-order and return requests were blocked with403 and no source calls. The report measured **two public GETs, one cache miss, one cache hit and zero writes**. Source links, observed USD prices, the test timestamp and unknown stock quantities were visible. No fixture catalog was substituted.

The public reader resolves only its fixed hostname to validated public addresses, pins TLS with hostname verification, and permits only anonymous currency verification and predictive product search. It captures no customer account data or cart identifiers. This is an unaffiliated public-data test, not an authorized Allbirds merchant/customer integration. Automated reader identity/consent uses local fixture sessions; the operator browser login is real Keycloak. Each run uses and removes its own PostgreSQL database and preserves a safe public result snapshot locally. No hosting, purchase, checkout, private-order read or return mutation was performed.

## Local mock business and scenario dashboard — 2026-11-15

On `codex/afi-local-scenario-lab`, the full suite passed: **549 tests, 512 passed, 37 skipped**. The scenario acceptance test uses a fresh PostgreSQL database and an independently running HTTP merchant. It verifies cleanup of its own database rather than comparing cluster-wide database lists, which would race with concurrent local runs.

Actual browser verification traversed Keycloak operator login, opened `/lab` from the operator console, ran all ten scenarios, inspected cache evidence, and browsed the resulting merchant snapshot at `/mock-business`. The first run and a fresh repeat run both passed all ten checks. Restarting the launcher retained the prior report; reauthentication was required because setup reprovisions the test accounts. Catalog search and return-record inspection worked in the mock business UI.

The cache scenario proved two distinct intents made one product provider call, with authoritative/cached receipts respectively. A one-second test TTL expired and triggered a fresh read. The completed run showed two provider writes, two matching merchant return records, no unresolved operations, and the prepared revoked operation settled as denied. The lost-response case passed only after authoritative reconciliation, without another create. Tenant isolation, resource denial, a provider503, idempotency409 and HTTP/MCP403 after revocation were checked against actual service state.

Local control-route tests cover operator authentication, CSRF, reviewer permission, tenant/Host restrictions, rejecting bearer fallback and arbitrary inputs, concurrent-run rejection, retained evidence, and failure reporting. The default gateway does not install the lab routes. The fictional provider's snapshot/stats endpoints require its admin credential and dashboard reads do not inflate connector counters. The exported production OpenAPI remained unchanged.

The operator login is real local Keycloak; automated customer sessions inside scenarios are explicitly seeded fixtures. Browser customer login remains the separate manual `/delegate` flow. Scenario merchant data is captured before its temporary process/database are cleaned up; only the latest report/snapshot is retained. No website compiler, real business connector or hosted environment was tested or added in this change.

## Hosted staging preparation — 2026-11-14

On `codex/afi-hosted-keycloak`, the production dependency image built successfully. Docker Compose and Caddy configuration validation passed. Final topology checks confirmed only the edge proxy publishes ports80/443, the AFI runtime receives no database-owner credential, and Keycloak uses `start` rather than development mode.

Disposable containers ran the actual hosted bootstrap, migrations and identity provisioning. PostgreSQL confirmed the AFI login role has neither superuser nor RLS-bypass authority and both trusted staging account mappings exist. Keycloak started in production mode against its separate PostgreSQL database. The configured non-demo AFI container also started using the generated identity/company configuration and restricted application role. These containers were removed after verification.

The full regression suite passed: **540 tests, 503 passed, 37 skipped**. Four targeted generation/client tests cover private random credentials, exact OIDC configuration, no overwrite of existing deployment state, hostname validation and HTTPS-only remote bearer transport. Public TLS issuance, hosted browser login and the online business journey remain **unverified** because no cloud project, budget or domains have been selected. This is deployment preparation evidence, not a live deployment result.

## Local Keycloak login lab — 2026-11-14

On `codex/afi-keycloak-e2e`, Python 3.14.6, Keycloak 26.8.2 and PostgreSQL 17:

- Full regression suite: **536 tests, 499 passed, 37 skipped**. PostgreSQL cases used fresh disposable databases. Skips include optional browser/dependency cases; they are not passes.
- Four lab boundary/lifecycle tests also passed separately after the final setup edits. They cover required configuration, loopback/database restrictions, fixture-only connectors, real PostgreSQL startup, demo-key rejection and pool cleanup.
- Actual browser customer and operator sign-ins traversed Keycloak's authorization-code + S256 PKCE flow and AFI's callback. Secure session cookies worked on `http://localhost` without relaxing production HTTPS configuration.
- Customer consent issued an order-scoped agent credential. The independent MCP SDK client submitted a return; the separate merchant contained **zero** returns before approval.
- Operator approval caused one durable worker operation and **one** separate merchant return. The console and MCP status reported `succeeded` with a `verified` receipt matching that merchant return ID.
- A permitted order read succeeded; an order outside the grant returned the non-disclosing HTTP 404. Revoking access blocked the old credential with HTTP 403 and caused the MCP client to fail authorization. Both credentials created during manual testing were revoked.
- Browser public inspection of `https://www.allbirds.com` returned HTTP 200 and a partial 64 KiB content sample with a Shopify script hint. The report explicitly retained `private_access=false` and `write_ready=false`.
- The consent form now accepts plain order IDs and normalizes them into typed `order:` references; this was exercised through the actual browser.

This is local fixture evidence. Hosted Keycloak, HTTPS deployment, real merchant authorization and real transactions were not tested. The repeatable commands and test accounts are in [the login lab guide](local-login-lab.md).

Recorded on 2026-11-13 against `main` at `9a884c2` with Python 3.12.16, FastAPI 0.141.1, Pydantic 2.13.4, Uvicorn 0.52.1, httpx 0.28.1 and Playwright 1.65.2 (headless Chromium). This report covers the local reference implementation only. It is not evidence of production readiness. Requirement-by-requirement results are in [acceptance-matrix.md](acceptance-matrix.md).

## What was run

```bash
python -m pip install -e .
pip install -r tests/ui/requirements.txt && python -m playwright install chromium
python -m unittest discover -s tests -v
python scripts/export_openapi.py && git diff --exit-code docs/openapi.json
```

| Tree | Tests | Result |
| --- | --- | --- |
| `main` at `9a884c2` plus this PR's gateway-level CP 06 and CP 01 tests. Beyond the four verification suites, `main` now runs the engine through the per-tenant connector registry ([#30](https://github.com/ndalia/afi/pull/30)) with `http` registered, and on the PostgreSQL ledger when a DSN is set ([#35](https://github.com/ndalia/afi/pull/35)) | 427 | OK (skipped=62, all PostgreSQL) |

The exported OpenAPI matched the committed `docs/openapi.json`. A fresh virtual environment on `d75f875` installed the package with `gateway/static` (`app.js`, `demo.js`, `index.html`, `styles.css`). The Starlette `TestClient` deprecation warning still appears and does not fail the run.

## Independent suites

Verification owns these suites, separate from implementation owners' unit tests. They use only the public HTTP API, plus a subprocess where a real process exit is needed; CP 06 also has one component-level check, noted below. They assert effects at the provider's own records, the demo table or the fake provider's admin API, not just at HTTP status codes.

- **Isolation** (`tests/isolation/`, 16 tests): cross-tenant and cross-customer direct reads, lists, metrics, policy, receipts, plans, events, approvals and reconciliation. Cache and replay after an order transfer, policy change, scope revocation or customer rebinding.
- **Crash recovery** (`tests/e2e/test_crash_recovery.py`, 5 tests): a child process is killed with `os._exit` at the pending, before-write and after-write boundaries, then a new process recovers on the same database. Committed writes are verified without a second write. Unknown writes stay unresolved and are never retried.
- **Evaluation** (`tests/evaluation/`, 12 tests): fee boundary and currency, missing input, altered, stale and expired approvals, conflicting and concurrent decisions, duplicate submissions and overlapping approvals.
- **Company profiles** (`tests/e2e/test_company_profiles.py`, 32 tests): fail-closed startup on unimplemented kinds and on `http` connectors without the write and lookup guarantees, demo fallback and bad bindings. Inline-secret rejection without echo. `/v1/workspace` redaction and operator-only access. Disabled capabilities are hidden and refused, including after planning, while deny, approval replay and idempotent replay keep their recorded outcomes. CP 06 binds an `http` connector with the real `http_factory`: with its credential unset, unrelated or empty, it serves no capability and the workspace reports `missing_credentials` without naming the credential. This runs against `ConnectorRegistry`, and again through the running gateway below.
- **`http` company through the gateway** (`tests/e2e/test_http_company.py`, 3 tests): `create_app` loads an `http`-only profile pointed at the fake provider in its own process. With the credential unset or empty, the gateway starts, `/v1/workspace` reports `missing_credentials` without naming the credential or URL, reads and writes get 403 `capability_not_enabled`, and the provider records no return. With it set, `orders.track` is served by the provider, and an approved return lands once in the provider's records for the right tenant, order and customer, and a replayed approval adds none.

## Findings

| ID | Finding | Owner | Status |
| --- | --- | --- | --- |
| F-01 | After a crash leaves a write unresolved, a new request for the same order is planned, approved and written under a new key. Only the demo provider's one-return-per-order rule prevents a duplicate. | 01 (engine), reviewed by 04 | Fixed in #21 (`order_operation_unresolved`). Passing test in #8; it errored against the engine before #21 |
| F-02 | Secrets under unflagged or compound setting names, and URLs with embedded `user:pw@`, passed profile validation | 00 | Fixed in #14 |
| F-03 | A rejected inline secret value was printed in the startup error | 00 | Fixed in #14 |
| F-04 | The company profile counted an empty credential as configured, so `/v1/workspace` and the capability list advertised a capability the registry would not bind | 00 | Fixed in [#27](https://github.com/ndalia/afi/pull/27). The CP 06 test failed on `2d2aa8b` and passes on `d75f875` |

## Limits of this evidence

- The demo provider shares the gateway's SQLite file, so its "independent" table does not prove behavior against a separate provider, network partitions or a real consistency model. Brief 01's fake provider (#19) is driven through the running gateway by `tests/e2e/test_http_company.py`, but it is still a local test double, not a provider sandbox.
- The 62 skipped tests are the PostgreSQL ledger's. They need a disposable server (`GATEWAY_TEST_POSTGRES_DSN`) or the `postgres` extra, so verification has not run the ledger.
- The HTTP connector (#19) is now reached through the API (CP 06). The outbox worker (#15) dispatches only in PostgreSQL mode (#35), and identity contracts (#10, #24) have only their owners' unit tests, so no verification suite reaches either through the API.
- The browser suite is the console owner's (06), run here in headless Chromium; verification wrote no browser tests of its own.
- Not run: a real MCP or HTTP agent client (09), website discovery and Connection Lab (11, 12), knowledge, runtime, routing and optimization (13 to 16), and any provider sandbox (05).
- No load or latency measurement was taken, so this report makes no performance or capacity claim.
- Runbooks are on `main` (#16) in `docs/runbooks/` but were not rehearsed, because there is no staging environment.
- Still open for people to supply: merchant and provider account, delegated authorization and consent, the fee and currency model, operator staffing, commercial validation and launch approval.

## November 14 MCP transport verification

With the optional `mcp==2.3.0` extra installed, `PYTHONPATH=. python -m unittest discover -s tests -q` discovered 465 tests: 358 passed and 107 were skipped. The import path is propagated to crash-test subprocesses in this local environment. Skipped suites require separately configured Postgres or browser dependencies; this run does not verify those services.

Ten SDK client/ASGI tests verify the actual tool protocol, schemas, tenant/customer isolation, revoked scopes, strict request input, replay/conflict, approval/uncertainty, write kill switch, protocol authentication and Host/Origin checks. A tenth test launches independent gateway and provider processes, injects commit-then-timeout, and verifies reconciliation against the provider's own return record without a second effect. These are controlled fixture results, not merchant sandbox transactions or model-planning evaluations.

The standalone `examples/clients/mcp_client.py` was run against the gateway on loopback port 8027. It listed the three tools, discovered Maison Demo, submitted order tracking, and retrieved the same successful intent and receipt. Ten read-only fixture questions were added for later model-usability evaluation; no model was called and no model accuracy was measured.

## November 14 OIDC, customer consent, and public website verification

With the identity, PostgreSQL and MCP extras installed, the full suite discovered **532 tests: 495 passed, 37 skipped**. It ran against disposable databases on a real local PostgreSQL 17 server. The skipped checks are browser-dependency/configuration-dependent suites; they are not counted as passed. A clean identity-only virtual environment also passed all eight browser-login/consent route tests, without relying on MCP dependencies.

New evidence includes real RSA-signed fake-issuer ID tokens, PKCE, nonce/issuer/audience/expiry/signature rejection, browser-bound single-use callbacks, secure opaque sessions, current server-side memberships, CSRF, one-time agent keys stored as digests, expiry/renewal, scope/resource restrictions, grant replacement/revocation, and least-privilege database provisioning. The actual external identity provider has not been configured or authenticated.

Configured non-demo app tests use PostgreSQL identity/session/grant records and a separate HTTP fixture provider. Customer consent followed by operator approval and worker dispatch produces one independently verified return. Revocation before dispatch produces no external effect. These tests seed already-verified sessions; signed OIDC browser-login verification is exercised separately by the fake-issuer route tests. No real merchant mutation occurred.

The public inspector's tests cover private/mixed DNS answers, per-redirect validation, pinned TLS hostname/IP, connection fallback, deadlines, byte sampling, socket lifecycle, malformed HTML, and independent local HTTP fixtures. Through the operator console, a real public Allbirds homepage inspection returned HTTP 200, sampled 64 KiB, and reported an explicitly unverified Shopify script hint. `private_access` and `write_ready` remained false. The browser check also confirmed the existing demo sign-in and company setup path still work.

JavaScript syntax, Python compilation, generated default OpenAPI, and whitespace checks passed. Production provider login, the real merchant/account mapping, deployed HTTPS, and live transactions remain unverified. Shared edge limits, offboarding synchronization/back-channel provider logout, and retention/restore procedures remain deployment gates.
