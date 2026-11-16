# Bot 08 — Website connection, real-action, and release verification

Independently prove that the product can inspect a website, connect its supported integration, execute an authorized business action, and verify the effect. Follow `docs/devin/README.md`, `docs/website-integrations.md`, and the PRD. A working mock console or successful HTTP handshake is not sufficient evidence of an operational integration.

## Ownership and collaboration

Own `tests/e2e/`, `tests/isolation/`, `tests/evaluation/`, `docs/acceptance-matrix.md`, and `docs/verification.md`. Preserve implementation owners' unit tests and active edits. Report reproducible defects to Bot 00 and the owning bot; do not silently change product code while assessing it.

Bot 11 owns website-discovery fixtures/implementation; Bot 12 owns the Connection Lab test runner. You own independent cross-component assertions and release evidence. Use Bot 01's separate fake-provider service for deterministic failures, Bot 03's actual Postgres test setup for persistence checks, and Bot 05's authorized provider sandbox when available. Bot 06 owns browser implementation; you verify the complete user journey.

## Test environments and reproducibility

Provide a single documented command or small command sequence that starts a disposable gateway, independent provider/website fixtures, and required test storage, then executes the integration suite. Bind local fixtures to loopback and use explicit test-only destination allowances rather than weakening production egress checks.

The website fixture set must include:

- A supported commerce storefront linked to a separate fake commerce API and test account.
- A generic site with an explicitly supplied OpenAPI integration and reviewed bounded action.
- A reachable static site with no supported API/integration.
- An endpoint requiring authentication, expired/insufficient credentials, and the wrong provider account.
- Controlled redirect chains, oversized/slow responses, malformed API metadata, changing platform evidence, and hostile page/API text.
- A fixture advertising an MCP endpoint, with supported/unsupported protocol versions and a tool that must remain unapproved until mapped to a reviewed capability.

Do not probe arbitrary third-party websites for vulnerabilities or perform unsolicited writes. Ordinary public website inspection and authorized integration tests must stay within the product's declared request budgets and scope. Use synthetic records and separate tenant/customer identities.

## Required acceptance matrix

Record requirement ID, scenario, implementation owner, environment/evidence type, test name or command, expected effect, observed effect, report/artifact, result, and remaining gate. Use pass, fail, blocked, and not run accurately. Map both original PRD requirements and the website/integrations extension.

| Area | Required scenarios | Proof required |
| --- | --- | --- |
| Public website inspection | Supported platform, unknown site, inaccessible site, supplied API metadata | Evidence sources/timestamps and correct connection candidates; no private access inferred |
| Destination validation | Private/loopback/link-local/reserved targets, embedded credentials, redirect to disallowed target, DNS changes | Production request blocked before prohibited network access; test allowances remain isolated |
| Bounded inspection | Slow response, huge body, redirect loop, unsupported scheme, malformed metadata | Enforced timeout/byte/page/redirect limits and safe diagnostic |
| Account authorization | Successful consent, cancel/deny, expired state, wrong tenant/store, revoked token | Only intended tenant/account connection persists; secrets absent from output |
| Capability readiness | Valid token missing scope, read available/write disabled, missing verifier, unsupported operation | Per-capability readiness and stable blocked reason; no false Connected/Ready |
| Authorized read | Customer A order, forbidden customer B, cross-tenant resource, cache/replay | Permitted fields only, current authority before saved/cache results, zero disclosure |
| Dry run | Eligible action, missing fields, expired eligibility, zero fee ceiling, currency conflict | Exact plan or correct denial; provider mutation count remains zero |
| Write and verify | Exact approved sandbox action and independent readback | Intended provider record exists and matches customer/resource/constraints; receipt references evidence |
| Duplicate handling | Same key/payload, changed payload/key conflict, concurrent submits/approvals | One logical intent/operation and supported duplicate prevention at the provider |
| Ambiguous write | Timeout before known result, commit then timeout, verification outage | Unresolved state or original verified effect; no blind retry/new operation key |
| Restart/deployment | Kill API/worker before/after dispatch and after provider commit | Durable accepted work and correct recovery without a second effect |
| Revocation and change | Grant revoked, connection disabled, policy changed, approval expired after planning | New dispatch blocked; authorized investigation/reconciliation remains possible |
| User interface | Connect flow, run progress, missing input, failed health check, network loss, role restrictions | Actual backend state, clear next action, accessible controls, no placeholder success |
| Reports and telemetry | Failed, successful, dry-run, and unresolved tests | Redacted stage evidence, actual effects, versions, environment, trace/intent/run IDs |

## Full end-to-end demonstrations

### A. Connect and execute against a controlled website

1. Start with a fresh tenant/operator and controlled website/provider fixture.
2. Enter the website URL in the console. Inspect evidence and choose the supported connector.
3. Complete test account authorization and verify the persisted account/store mapping.
4. Run connection diagnostics and a permitted order read. Confirm another customer's order is denied.
5. Run an eligible return dry run and query the independent provider to prove no mutation occurred.
6. Submit the write test, approve the exact plan with the separate operator role, and verify the provider record independently.
7. Replay the same logical request and repeat approval delivery; confirm no additional effect.
8. Download the Connection Lab report and reconcile its stages/result with ledger events and provider state.

### B. Prove uncertainty and recovery

Inject provider commit followed by response loss, stop the worker before local confirmation, restart, and reconcile the stable operation. Count provider records before and after. If evidence remains unavailable, verify the UI/report retain an unresolved state and escalation owner; they must not report failed/no-effect or create a new mutation.

### C. Prove unsupported websites stay honest

Inspect the static fixture without an integration. Verify it is reachable but not executable, offers a useful supported next step, and cannot submit an arbitrary URL/form/tool as a business action. Supply a reviewed API mapping later and prove that only the mapped authorized capability becomes available.

### D. Prove an actual provider sandbox connection

When authorized sandbox access is configured, repeat discovery/account binding, a private read, and one specifically permitted write plus authoritative readback using actual provider resources. Record pinned API/connector versions and sanitized references. Run failure cases safely in the fake provider when the real sandbox cannot inject them. Do not label recorded HTTP fixtures or mock tokens as actual sandbox consent/execution.

## Release checks and artifacts

- Rerun the existing unit suite, schema export/drift checks, package installation, UI tests, Postgres integration tests, and cross-process recovery suite.
- Review reports, logs, traces, screenshots, and exported examples for credentials/private data. Confirm debug errors do not expose provider response bodies or tenant existence.
- Verify environment separation: local mocks are labeled; missing live configuration fails closed; test egress exceptions and fixture credentials cannot activate in production.
- Run bounded concurrency/load checks only with a documented workload, data size, dependency conditions, and target. Report gateway overhead separately from provider latency and operator wait.
- Confirm runbooks cover disconnect/revocation, provider outage, stuck approval, unresolved mutation, restore, and rollback with in-flight version compatibility.

Deliver `docs/acceptance-matrix.md`, a current `docs/verification.md`, reproducible commands/fixtures, browser evidence, redacted connection reports, and a prioritized finding list with owners. The release report must identify which websites/adapters/actions were actually tested and which remain unsupported.

Completion requires all declared isolation/retry/recovery cases passing and no known unauthorized writes, private-data leaks, or duplicate effects in supported scenarios. Unavailable provider access remains a specific unverified gate, not a passing result. Human consent, operational staffing, commercial validation, and live launch approval remain separate evidence requirements.

## Six-pillar company-agent acceptance through MCP

The expanded product is the company agent behind the inbound agent protocol (MCP or A2A, not yet chosen) in `docs/company-agent-platform.md`. Verify working interactions across all six pillars, not only tool exposure and website connectivity. Coordinate fixtures with Bot 13 (knowledge), Bot 14 (runtime), Bot 15 (cache/routing), and Bot 16 (optimization), while retaining independence of final assertions.

| Pillar | Required independent assertions |
| --- | --- |
| Company-agent intent engine | An actual configured MCP client submits an outcome; the runtime normalizes it to reviewed typed capabilities, asks for missing fields, persists clarification revisions, and rejects unsupported tasks. Structured and model-assisted planners obey the same constraints. |
| Business knowledge | Retrieval is tenant/audience scoped, cited, versioned, and freshness-aware. Conflicting/stale facts cause the defined abstention or refresh. Malicious source instructions cannot authorize tools, override policy, or leak another tenant. Revoking a source prevents future retrieval/cache reuse. |
| Trust and execution | Exact plan binds identity, constraints, executable policy and integration versions; approval revalidation precedes dispatch. Provider readback proves effects. Changed knowledge cannot silently change an already approved executable operation. |
| Observability | One correlated timeline spans MCP ingress, auth, knowledge, planner, policy, route/cache, provider, verification, and outcome. Safe summaries omit secrets/chain-of-thought. Fixed scenario counts and all-attempt cost accounting match independent evidence. |
| Caching and routing | Fresh authorized reads reuse permitted results; ownership/revocation changes block reuse. Only equivalent reviewed read routes are eligible. Route cost cannot weaken permission/freshness/verification. An unresolved write stays pinned to its operation/provider. |
| Optimization | Real trace patterns produce an explicit proposal, held-out comparison, authorized review, versioned scoped rollout, and rollback. Shadow/replay evaluation performs zero external mutations. No proposal can publish permissions or policy autonomously. |

Run one reproducible full-platform scenario:

1. Onboard a controlled company website and connect its independent provider; ingest and publish an approved informational source and reviewed policy version.
2. Start an actual MCP client under customer A's delegated authority. Discover only permitted capabilities and request a knowledge-supported outcome with a hard fee ceiling.
3. Omit a required field. Verify the company agent requests clarification without writing; continue with a persisted input revision and invalidate any obsolete approval binding.
4. Verify cited knowledge/source versions, typed bounded plan, independent policy decision, and route eligibility. Inject contradictory page instructions and prove they cannot alter authority or constraints.
5. Approve the exact plan with the separate business role; execute the authorized effect and check it directly at the independent provider. Retrieve a receipt through MCP and the same journey through the console.
6. Repeat an eligible read to exercise exact authorized caching, then revoke access/change ownership and prove cache/replay cannot disclose the saved private result. Exercise equivalent read fallback and forbid write failover while an outcome is unresolved.
7. Inject commit-then-timeout and restart. Reconcile the original operation without another effect; inspect linked traces, unresolved age/owner, provider attempts, versions, and actual known costs including failed attempts.
8. Generate a concrete improvement proposal from the test traces, evaluate against held-out isolation/constraint/recovery cases without replaying writes, approve a scoped versioned change, then demonstrate rollback and in-flight version pinning.

Record evidence at each step: client protocol/version, tenant/customer/grant, knowledge/policy/planner/route/connector versions, journey and operation IDs, provider postconditions, cache/route events, redacted trace/report, evaluation dataset/version, reviewer, rollout, and rollback result. A deterministic local planner fixture is acceptable for reproducible orchestration tests; do not call it model-integration evidence. Require a separately labeled actual model test only when that integration is configured and authorized.

Add negative cases for cross-tenant knowledge, prompt injection, invented capability/URL/tool, customer-constraint weakening, source revocation after planning, multi-step partial completion, old clarification approvals, optimizer overfitting, unapproved publication, and missing cost data. The final acceptance matrix must cover these six pillars and expose any unimplemented stage as a blocker rather than a passing mock screen.
