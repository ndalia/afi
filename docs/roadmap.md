# Agent Gateway implementation roadmap

This roadmap turns the product requirements into a sequence for two founders. Estimates assume full-time work, a responsive merchant, and a cooperative external-agent partner. They are planning ranges rather than delivery commitments. A failed release gate changes the schedule.

## Updated delivery priority

The current build plan is [Devin assignments](devin/README.md), guided by [company-agent requirements](company-agent-platform.md) and [website integration requirements](website-integrations.md). Deliver runnable product slices in this order:

1. Website URL → evidence-backed discovery → authenticated fixture connection → readiness tests → reviewed capability → read/preview/action/verification/report, across independent HTTP systems.
2. Independent MCP client → company-agent intent understanding → scoped business knowledge → typed plan/clarification → common trust/execution service → verified result and observable journey.
3. Repeat with a real authorized provider sandbox; add Postgres, durable workers/reconciliation, production identity, limits, and operational release evidence in parallel with the product slices.
4. Demonstrate measured authorized caching/routing and trace-backed optimization with held-out evaluation, business approval, versioned rollout, and rollback.

MCP and the company-agent runtime are core workstreams rather than deferred protocol experiments. The six pillars must each have implementation and acceptance evidence. Keep the original staged pilot/customer/commercial gates below, but use the updated linked plan for engineering task assignment and merge order.

## 1 Review the supplied foundation

**Expected effort:** Several days to review, run, and adapt the starter.

Run the app and tests from a fresh checkout. Use the console and direct HTTP examples to inspect discovery, product search, order tracking, a valid return, a policy denial, missing input, another customer's order, idempotent replay, and timeout-after-write reconciliation. Read the stored trace for each case.

Agree on the exact semantics of a successful `returns.create`: a return record exists for the intended order under the agreed fee and policy. It does not imply a refund, warehouse receipt, or shipping label unless those become separate verified outcomes.

Review the production gaps before modifying infrastructure. Fixed demo keys, SQLite fixture data, an in-memory rate limiter, and manual reconciliation are intentional local simplifications. Production mode fails closed until a real identity and connector implementation exists.

**Exit gate:** Both founders can explain the request identity, approval binding, operation ledger, and ambiguous-write path, and can demonstrate the cases without hidden manual database edits.

## 2 Validate the first customer and distribution path

**Expected effort:** One to two weeks, overlapping technical work.

Recruit five to eight discovery conversations across customer experience, commerce engineering, and agent developers. Ask about concrete recent workflows rather than opinions about agent adoption. Request the steps, systems, failure cases, volume, manual time, and business owner for one post-purchase task.

Select a merchant with an accessible sandbox, a narrow return policy, a technical owner, an operator, and a willing pilot cohort. Select an agent-side integration that can actually send authorized requests. A generic promise that all assistants will discover the endpoint is not a distribution plan.

Write a one-page pilot agreement covering scope, success criteria, staffing, data handling, permitted actions, customer consent, fees, and the stop condition for unsafe behavior. Agree how the existing workflow will serve as a baseline.

**Exit gate:** A named sponsor commits to the pilot, the technical owner supplies a permitted sandbox, and there is a credible source of consented agent traffic. If this gate fails, continue discovery before building broad integrations.

## 3 Establish production identity and persistence

**Expected effort:** Two to three weeks; first adapter work may run in parallel.

### Workstream A

- Integrate an established authorization provider and define client, customer grant, and operator identities.
- Implement short-lived audience-bound credentials, scopes, revocation, and account ownership checks.
- Add operator login and a small role set for viewing, approving, editing policy, and managing connectors.
- Move durable records to PostgreSQL with explicit migrations and tenant-scoped repository methods.
- Add immutable policy and plan versions with actor and change reason.
- Implement durable acceptance and dispatch using an outbox plus worker or workflow service.

### Workstream B

- Separate mock fixture reads from provider reads behind the connector interface.
- Add environment-aware connector configuration and managed secrets.
- Create a deployment pipeline, staging environment, TLS, logs, and backups.
- Add shared request limits, tenant budgets, pagination, and request trace IDs.
- Update the console to show authenticated operator context and remove demo credentials.

**Exit gate:** Access and revocation tests pass; tenant isolation covers results, events, caches, lists, and approvals; a worker restart preserves accepted work; a database restore has been exercised; production cannot fall back to demo identities.

## 4 Implement one live commerce adapter

**Expected effort:** Two to three weeks, partly parallel with foundations.

Begin with product and order reads in a provider sandbox. Establish the exact mapping from delegated customer account to provider customer identity. Reject requests when that mapping is missing or ambiguous. Filter fields to the minimum needed by the capability.

Implement return creation only after documenting its provider contract: input, scope, eligibility, side effects, idempotency behavior, request limits, verification query, retention horizon, and known error types. For Shopify, check the exact mutation and version rather than assuming all writes support the same idempotency mechanism.

Exercise timeouts before dispatch, during dispatch, after provider commit, and during verification. Add repeated and concurrent approval tests, stale policy tests, unavailable verification, unexpected provider fields, and partial result scenarios. Prove that the verifier checks the intended resource and values.

Add durable reconciliation with bounded retries and a human escalation queue. No-result-after-write is not automatically a failure; the provider's consistency model and evidence determine the next action. Implement a connector kill switch that stops new writes while preserving investigation.

**Exit gate:** The sandbox can complete an approved operation and recover the defined failure cases without duplicate effects. The merchant reviews the exact allowed scope and escalation path. The verifier has an authoritative source of truth.

## 5 Run the controlled pilot

**Expected effort:** Two to four weeks.

Start with a small consented cohort and staffed operating hours. Keep approvals enabled for writes. Review every unsuccessful, denied, or unresolved case daily. Record whether each issue arose from intake, identity, policy, provider behavior, verification, or the operator workflow.

Measure real traffic separately from synthetic testing. For real eligible cases, track verified completion, elapsed time, staff touches, provider calls, and cost per outcome. Compare against the agreed baseline. Report policy denials and malformed requests separately rather than hiding them in the success denominator.

Expand traffic only after the safety and operational gates remain stable. A temporary increase in manual review may be appropriate when adding a new customer cohort or policy revision. Do not optimize away approval merely to improve a headline completion rate.

**Exit gate:** The merchant sees enough value to pay or renew, the agent integration supplies useful traffic, unresolved writes are owned and resolved within the agreed process, and human review cost is sustainable.

## 6 Demonstrate repeatability

**Expected effort:** Start after pilot evidence; estimate from the first integration.

Onboard a second merchant using the same capability identifiers, response contract, execution engine, and connector where possible. Measure setup time and the fraction of custom logic. Identify which differences belong in policy configuration and which expose an overly broad domain model.

Add one protocol adapter because a real client needs it. Pin the chosen MCP or A2A version and test authorization, discovery, input handling, status mapping, and cancellation semantics. Keep the core engine independent of the transport.

Develop a small library of failure cases and connector verification contracts. These are reusable operational assets. Add model-assisted intake only if a measured integration bottleneck exists and the model can be evaluated without weakening the execution boundary.

**Exit gate:** The second merchant onboards substantially faster than the first, the same safety tests remain valid, and the product's value survives without bespoke founder operation for every task.

## 7 Backlog by priority

| Priority | Task | Owner suggestion | Acceptance evidence |
| --- | --- | --- | --- |
| P0 | Customer and agent-partner discovery | Both | Concrete workflow, sponsor, cohort, and baseline |
| P0 | Delegated identity and operator auth | Reliability founder | Consent, scope, expiry, audience, revocation tests |
| P0 | Provider ownership mapping | Integration founder | Same-customer access and forbidden-customer tests |
| P0 | PostgreSQL ledger and migration path | Reliability founder | Durable acceptance and restart recovery |
| P0 | Live return operation and verifier | Integration founder | Sandbox receipt backed by provider state |
| P0 | Ambiguous-write reconciliation | Both | Commit-then-timeout resolves without duplicate effect |
| P0 | Safe deployment and operations | Both | Secrets, TLS, restore, alerts, kill switch, runbook |
| P1 | Console review workflow | Integration founder | Operator resolves cases without developer intervention |
| P1 | Shared quotas and backpressure | Reliability founder | Noisy tenant and provider outage tests |
| P1 | Outcome and cost reporting | Both | Dashboard reconciles with auditable events |
| P1 | Second merchant onboarding | Both | Reused contract and measured setup effort |
| P1 | Demanded protocol adapter | Integration founder | Client interoperation and conformance tests |
| P2 | Additional connectors and capabilities | Both | Verified demand and operation-specific safety contract |
| P2 | Model-assisted interpretation | Integration founder | Held-out evals, constraint preservation, abstention |
| P2 | Gated optimization proposals | Reliability founder | Shadow results, approval, rollout, rollback |

## 8 First ten engineering tickets

1. **Extract the read adapter boundary.** Move catalog retrieval, order retrieval, and ownership evidence into typed provider methods while retaining the mock adapter and existing tests.
2. **Define delegated grant records.** Specify tenant, client, customer, scopes, resource restrictions, expiry, revocation, and audit fields before wiring an auth vendor.
3. **Replace fixed-key authentication.** Introduce validated claims and operator sessions; ensure missing configuration cannot enable demo mode in production.
4. **Introduce PostgreSQL migrations.** Preserve idempotency uniqueness, tenant scope, operation identity, and event ordering during the migration.
5. **Implement durable dispatch.** Persist an outbox event with accepted work, claim it safely, and make dispatcher delivery repeatable.
6. **Build provider read integration.** Prove account ownership and returned-field filtering before any write permission is granted.
7. **Implement the approved return operation.** Pin the API version and document its retry, verification, and duplicate behavior.
8. **Automate reconciliation.** Schedule bounded verification attempts and escalate unknown results with evidence and an assigned owner.
9. **Add operator decision controls.** Show the bound plan, current version, expiry, execution evidence, and an unambiguous decision result.
10. **Run a sandbox failure exercise.** Inject credential revocation, policy changes, provider throttling, network loss, and worker restart; publish the supported guarantees and remaining gaps.

## 9 Deferred work

Keep general workflow builders, large connector catalogs, autonomous negotiation, payments, refunds, semantic caches for private data, model fine-tuning, cross-tenant recommendation models, global discovery, and elaborate pricing systems out of the first pilot. Revisit each only when customer evidence identifies a specific constraint on useful adoption.

The platform becomes credible through a small number of reliable, repeatable outcomes. The next milestone is a real authorized request that reaches a verified business result under ordinary conditions and a controlled failure.
