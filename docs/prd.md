# Agent Gateway product requirements

**Working name:** Agent Gateway  
**Document version:** 0.1  
**Prepared for:** Neha Dalia and the founding team  
**Date:** November 13, 2026  
**Decision:** Build a business outcome gateway, beginning with a narrow post-purchase commerce workflow. Validate useful agent traffic, safe fulfillment, and willingness to pay before expanding the platform.

## Scope update — company agent, MCP, and website integrations

The expanded build target is a **company agent behind a required inbound agent-protocol interface (MCP or A2A; the protocol is not yet chosen)**, connected to reviewed business integrations and testable through website onboarding and a connection lab. The six required product pillars are intent understanding, business knowledge, trust/execution, observability, caching/routing, and evaluated optimization.

Read [Company-agent platform requirements](company-agent-platform.md) and [Website integrations and action testing](website-integrations.md) with this PRD. Those specifications supersede earlier target-scope statements below that defer MCP, company-agent planning, or the complete feedback loop. The starter descriptions below remain a record of existing implementation; the new specifications do not claim those features are built. A2A and unrestricted browser automation remain separate work.

The next acceptance journey is: enter a website URL, inspect integration evidence, connect an authorized account, test capability readiness, publish a reviewed operation, submit an outcome through an independent MCP client, plan using scoped knowledge, approve/execute through the common service, verify provider state, inspect the journey, and evaluate an improvement. Start with independent fixture systems, then repeat in a real authorized provider sandbox. Preserve all authorization, constraint, approval, idempotency, uncertainty, and verification invariants.

Assignments and delivery dependencies are in [the Devin work plan](devin/README.md).

## 1 Purpose and product definition

Agent Gateway gives a business one controlled interface through which external agents can discover supported outcomes, submit structured requests, and receive an authoritative result or an explicit next step. The gateway translates an authorized request into the business's existing systems while enforcing customer permissions, company policies, approval requirements, operational limits, and outcome verification.

The first useful promise is concrete: an authorized personal assistant can find a product, track its customer's order, or request a return without learning the merchant's internal APIs or repeatedly asking a person to navigate a website. The merchant can see who asked, on whose behalf, what was allowed, what happened downstream, and whether the result was verified.

The product owns the business contract and the reliability of fulfillment. External agents retain their reasoning, conversations, and user relationship. Existing commerce and enterprise systems remain authoritative for orders, customers, inventory, and transactions. An optional model may later interpret requests or propose plans, but executable authority remains in typed capabilities and deterministic policy checks.

This document specifies both the target product and the first implementation. The accompanying repository is a local, runnable proof of the important execution semantics. It includes a mock commerce adapter, fixed demo identities, a SQLite operation ledger, an API, and an operator console. It does not provide live Shopify, Zapier, Pipedream, MCP, A2A, OAuth, payments, or an LLM integration. Those items have separate release gates below.

### Product principles

1. **Advertise outcomes clearly.** Agents need a discoverable capability catalog, schemas, limits, and status semantics; an unexplained intent endpoint is insufficient.
2. **Bind every action to authority.** Agent identity, customer delegation, and business approval are different facts and are verified separately.
3. **Make uncertainty visible.** A timeout after a write is an unknown outcome until checked. It is neither proof of failure nor permission to repeat the write.
4. **Verify at the system of record.** A transport success, connector acknowledgment, or persuasive model response does not establish business success.
5. **Optimize within approved boundaries.** Routing and automation improvements must preserve authorization, constraints, and business policy.

## 2 Problem and opportunity hypothesis

Businesses expose information and actions across storefronts, account portals, support systems, internal APIs, automation tools, and staff. An outside agent trying to accomplish a customer task must otherwise discover those surfaces, interpret their changing semantics, obtain appropriate authority, coordinate steps, and determine whether the task actually completed. The business may see separate requests or tickets without a coherent view of the agent's journey.

The gateway hypothesis is that businesses will pay to make high-value outcomes reliably executable by third-party agents while maintaining control over policy and customer access. The hypothesis depends on actual agent-originated demand and measurable operating value. It does not assume a large volume of autonomous commerce already exists for any particular merchant.

The initial wedge combines three related jobs. Product search makes capabilities easy to try. Order tracking introduces private customer data and repeated reads. Return creation introduces policy, explicit constraints, approval, a side effect, and verification. Together they exercise the architecture without requiring payments, negotiations, fulfillment changes, or open-ended autonomy.

Potential value includes fewer repeated downstream calls, fewer incomplete requests requiring staff reconstruction, faster completion of eligible tasks, and clearer ownership of exceptions. These are proposed outcomes to measure in a pilot; the PRD makes no claim that they have been achieved.

### Why this team should test it

The team's stated experience in Azure reliability and personal-agent infrastructure is relevant to the difficult parts: identity boundaries, failure attribution, persistent workflows, concurrency, and recoverability. That experience provides a useful starting point for implementation and discovery. It does not replace evidence that a specific buyer has sufficient traffic, urgency, budget, and willingness to delegate execution.

## 3 Customer and user assumptions

### Initial customer profile

Recruit a digitally mature premium consumer brand with an accessible commerce system, a manageable post-purchase workflow, a named technical owner, and a customer experience leader who can sponsor a pilot. A merchant using Shopify is a practical integration candidate because the first adapter can stay focused on one system. A retailer already evaluating external agents is more attractive than a brand selected only for size or prestige.

The pilot should start with one merchant, one connected store, one region, one currency, and a small set of consenting test customers. Its return policy must be expressible as explicit rules. Complex bundles, partially fulfilled orders, cross-border returns, exchange pricing, refunds, and multi-store identity are later expansions.

### People and jobs

| User | Job to be done | Evidence of success |
| --- | --- | --- |
| Customer using a personal assistant | Complete an account task with few interruptions and predictable limits | Correct result, no unauthorized action, clear next step when blocked |
| External agent developer | Integrate once against stable capabilities and machine-readable results | First successful test without merchant-specific workflow code |
| Merchant customer experience operator | Approve or resolve exceptional work with sufficient context | Decision does not require reconstructing the journey from multiple tools |
| Merchant technical owner | Connect existing systems and control exposure | Limited credentials, observable failures, reversible capability disablement |
| Merchant business owner | Evaluate outcome quality and cost | Measurable fulfillment improvement with acceptable review burden |
| Gateway administrator | Maintain service health across tenants | Isolation, fair resource use, reliable incident diagnosis |

### Assumptions to validate

- Enough useful requests originate from external agents, or an agent partner can supply a consented pilot cohort.
- At least one buyer values reliable execution and control more than a thin tool wrapper.
- A first adapter and policy template can onboard a second merchant without extensive custom engineering.
- Customers can grant account-specific permissions through an acceptable consent flow.
- An operator can resolve ambiguous cases without weakening the authorization model.
- Each verified outcome has sufficient value to cover infrastructure, connector fees, and human review.

## 4 Goals and boundaries

### MVP goals

The MVP must show a complete authorized journey: discovery, input validation, resource authorization, policy evaluation, a bounded plan, approval when required, execution, verification, and an inspectable receipt. It must also show that denied, incomplete, duplicate, and ambiguous requests behave predictably. A clean success demo alone is insufficient.

The first live pilot must prove that one real connector can preserve these semantics under retries, stale data, expired credentials, provider throttling, and operator delay. The team should then demonstrate that a second merchant can reuse the capability contract and core workflow.

### Non-goals for the first release

The first release does not provide an agent marketplace, universal internet discovery, autonomous negotiation, arbitrary workflow generation, browser automation, payments, refunds, unsolicited customer outreach, or an agent identity network. It does not promise that ChatGPT, Claude, Muse, or any other named assistant will discover or install the service automatically. Distribution requires a concrete supported integration and an agent-side partner or user configuration.

It also does not automatically turn every existing endpoint or MCP tool into a safe customer capability. A connector must expose a reviewed operation with known authorization, retry, and verification behavior. The first release has no autonomous policy updates, model fine-tuning, or cross-tenant learning from private customer content.

### Delivery levels

| Area | Runnable starter | Live pilot requirement | Later platform |
| --- | --- | --- | --- |
| External interface | HTTP JSON and generated OpenAPI | Documented client integration and delegated auth | MCP or A2A adapters selected by demand |
| Fulfillment | Deterministic mock commerce operations | One real store adapter with verification | Multiple systems and multi-step workflows |
| Identity | Fixed local bearer-key mappings | OAuth or equivalent verified delegation and operator login | Enterprise identity, richer delegated grants |
| Durability | SQLite ledger and synchronous local execution | Durable worker orchestration and reconciliation | Partitioned workers and larger tenant fleet |
| Policy | Versioned return rules and approval setting | Reviewed policy publication and scoped roles | Richer policies and controlled experimentation |
| Optimization | Metrics and inspectable events | Human-reviewed changes against an evaluation set | Automated proposal generation and gated rollout |

## 5 Core user journeys

### Merchant onboarding

A technical owner creates a business workspace, verifies control of the connected account, and installs the connector with the minimum necessary permissions. The owner selects a capability template, maps its entities to the store's data, and tests resource ownership checks using permitted and forbidden customers. Policies are entered as explicit values with a named approver and an effective version.

The owner reviews the published capability catalog and examples, assigns operator roles, sets traffic and cost limits, and completes a dry run. Write capabilities remain disabled until duplicate handling, verification, and revocation tests pass. The starter replaces this flow with a fictional seeded business and keys; it demonstrates the resulting runtime, not production onboarding.

### Product discovery

An agent reads the capability catalog, selects `products.search`, and submits a query and optional price ceiling. The gateway validates the schema, checks the caller's scope, applies tenant policy, and returns structured product records from the adapter or an eligible cache entry. The response identifies the time and source of the data. Search results are information, not an inventory reservation or purchase commitment.

The starter uses a small fictional catalog and exact structured requests. Recommendations, semantic retrieval, ranking experiments, personal preference profiles, and commercial sponsorship are excluded. A future ranking system must keep disclosed business objectives separate from the customer's hard constraints.

### Order tracking

The customer authorizes an agent for their account. The agent submits `orders.track` with an order identifier. The gateway derives the tenant and customer from verified credentials, checks ownership before accessing cached content, retrieves permitted fields, and returns the order's current state. A request for another customer's order produces a non-disclosing denial or not-found response.

An agent polling the same request can retrieve the existing intent by ID. A new read intent can use a short-lived authorized cache result, with freshness visible in its trace. Clients should follow documented retry and polling guidance instead of issuing new requests continuously.

### Eligible return with approval

The agent submits `returns.create` with the order identifier, reason, and maximum allowed fee. The gateway checks identity, ownership, fulfillment state, return eligibility, existing returns, and fee constraints. It creates a plan describing the exact operation and the policy version used. If operator approval is required, no connector write occurs yet.

The operator sees the customer scope, order, reason, fee, policy version, expiry, and plan hash. Approval is tied to that plan. At execution time the gateway rechecks the relevant facts. If the plan is stale, the customer is no longer authorized, the policy changed, or the action would exceed constraints, the original approval cannot be used to execute a different operation.

After the adapter creates the return, the verifier reads authoritative state and confirms the intended order and return record. The final response includes a receipt. Creating a return is not issuing a refund; neither the starter nor the first approved scope moves money.

### Missing or conflicting information

If an input needed for a capability is absent, the service returns `needs_input` with machine-readable missing fields and a short explanation. It does not guess an order, infer consent from conversational tone, or silently replace a constraint. The starter resolves this by submitting a corrected request with a new idempotency key. A future resumable interaction must preserve the revision history and invalidate any approval tied to earlier inputs.

If a fee exceeds the caller's ceiling, the service returns a denial with a stable reason. Raising that ceiling is a new customer-authorized request. An operator is not allowed to substitute their approval for the customer's spending constraint.

### Timeout after a write

The provider commits a return but the connection fails before the gateway receives confirmation. The intent becomes `verification_pending`. The gateway retains the operation identity and evidence and does not declare that nothing happened. Reconciliation checks the provider's operation key or return records, confirms the existing result, and completes the same intent without creating another return.

If the result cannot be determined safely, the case remains unresolved and moves to an operator. An operator may investigate but cannot press a generic retry that bypasses the duplicate check. This distinction is a defining product requirement, not a rare implementation detail.

## 6 Capability discovery and request contract

`GET /v1/capabilities` returns the business identity and an authenticated catalog. Each capability has an identifier, title, description, JSON input schema, version, read-only classification, and approval metadata. The catalog tells an agent what outcomes are supported and how to structure a request. It should eventually include output schemas, scopes, expected duration, error codes, and customer interaction requirements.

The public-facing language should describe business outcomes, such as “create an eligible return,” rather than internal implementation steps. The same logical capability can route through a direct API today and another reviewed adapter later, provided the outcome contract is unchanged.

The initial request contract is:

```json
{
  "capability": "returns.create",
  "input": {
    "order_id": "ord_1001",
    "reason": "Wrong item received"
  },
  "constraints": {
    "max_fee_cents": 0
  },
  "note": "Please use the standard return process"
}
```

The `Authorization` header supplies the caller credential. The `Idempotency-Key` header supplies a caller-chosen identifier for this logical request; it is not authentication. The request body does not establish tenant, customer, role, permission, or approval. The optional note is untrusted context and never executable instruction.

Money uses integer minor units. The starter operates with the fixture's currency and does not support foreign exchange. Before a multi-currency pilot, the contract must add explicit currency and reject ambiguous comparisons. Unknown fields and unsupported capabilities fail validation rather than silently changing behavior.

### Versioning

API major versions are explicit in paths. Capability schemas, policy revisions, connector implementations, and workflow definitions have separate version identifiers. Existing intents retain the versions used to plan them. A breaking input or result change creates a new capability version with a migration window; changing a description alone must not change execution semantics.

Capabilities can be disabled independently during incidents. Discovery must not advertise a disabled write operation as available. A submitted request must still enforce current availability because a client may have cached an older catalog.

## 7 Functional requirements

Requirements marked **starter** describe the initial repository's intended local demonstration. **Pilot** requirements are release conditions for live customer use. Acceptance tests must verify actual behavior; these labels do not imply that production controls exist in the demo.

| ID | Requirement | Level | Acceptance criterion |
| --- | --- | --- | --- |
| CAP 01 | Publish a typed capability catalog | Starter | Agent can discover all three capabilities and required inputs without reading internal code |
| CAP 02 | Reject unsupported operations and unknown schema fields | Starter | Invalid capability or extra execution field produces validation failure and zero writes |
| INT 01 | Normalize validated inputs deterministically | Starter | Equivalent accepted payloads produce stable plan and request digests under the documented normalization |
| INT 02 | Ask for required missing information | Starter | Missing order or return reason produces `needs_input` and no side effect |
| AUTH 01 | Derive tenant and principal from server-verified credentials | Starter | Supplying a different customer in JSON cannot change authority |
| AUTH 02 | Enforce resource ownership before reads and cache use | Starter | A caller cannot retrieve another customer's order through direct requests, replay, or cached results |
| AUTH 03 | Separate agent and operator permissions | Starter | Agent credentials cannot list all journeys, approve, reconcile, or change policy |
| AUTH 04 | Verify consent, expiry, audience, scopes, and revocation | Pilot | Revoked or incorrectly scoped grants cannot execute or retrieve protected data |
| POL 01 | Evaluate return eligibility and fee limits | Starter | Out-of-window return or excessive fee is denied with a stable reason and zero writes |
| POL 02 | Version policies and require an expected revision on edit | Starter | Concurrent edit with an old version cannot overwrite the current policy |
| APR 01 | Bind approval to an exact plan and expiry | Starter | Wrong hash, expired approval, or changed policy cannot authorize the prior plan |
| APR 02 | Recheck live eligibility at execution | Starter | A change after planning is detected before connector mutation |
| APR 03 | Audit approver identity and decision | Starter | Trace identifies which operator approved or denied the request and when |
| EXE 01 | Deduplicate requests by tenant, principal, and idempotency key | Starter | Same key and payload return the existing intent; changed payload returns conflict |
| EXE 02 | Persist a stable downstream operation identity | Starter | Repeated approvals or reconciliation do not increase the mock write count |
| EXE 03 | Distinguish ambiguous write outcomes | Starter | Commit-then-timeout becomes `verification_pending` with no blind write retry |
| VER 01 | Verify a write against authoritative adapter state | Starter | Success requires the expected return associated with the correct order |
| VER 02 | Reconcile pending operations | Starter | The timeout fixture resolves to the original return with one total write |
| CACHE 01 | Cache only eligible read outcomes with tenant isolation | Starter | Repeated reads can hit the cache; private records never cross a tenant or customer boundary |
| LIMIT 01 | Apply caller request limits and `Retry-After` | Starter | An exhausted local allowance returns 429 and subsequent permitted traffic recovers |
| LIMIT 02 | Enforce distributed tenant budgets and connector quotas | Pilot | One noisy tenant cannot exhaust the whole worker pool or provider quota |
| OBS 01 | Persist journey events, decisions, and final outcome | Starter | Operator can inspect why an intent succeeded, waited, or was denied |
| OBS 02 | Compute operational counters from recorded work | Starter | Dashboard values reconcile with stored intents and operations |
| OPS 01 | Recover work across worker restart and deployment | Pilot | Injected crashes leave recoverable operations and do not cause unsafe duplicate effects |
| OPS 02 | Disable a connector or capability quickly | Pilot | New writes stop while authorized investigation and reconciliation remain possible |
| PRO 01 | Add a protocol adapter only with conformance tests | Later | Transport-specific auth, lifecycle, and discovery pass the selected protocol's tests |
| OPT 01 | Evaluate proposed changes before publication | Pilot | A routing or policy change cannot ship without required safety and outcome checks |

## 8 Business knowledge and policy

Business knowledge has three different forms. Authoritative transactional facts come from the system of record. Executable policy contains reviewed rules that constrain behavior. Informational content, such as product explanations or help articles, may support answers but must not expand authority or override executable policy.

The starter's policy is intentionally small: return window in days, return fee in cents, and whether return creation requires approval. Every edit increments a version. This makes the consequences of changing a policy visible and supports stale-plan rejection. The demo does not scrape a website and infer a policy from prose.

The pilot adds policy ownership, review and publication, effective time, change reason, and environment. Structured rules should cover which customers and order states qualify, excluded items, permitted quantities, existing return state, region, fees, and required review. A signed-off rule set must identify what happens when evidence is missing. The default is to request input, deny, or escalate according to the reviewed workflow; a model must not improvise a financially meaningful exception.

Each plan stores the policy version and relevant evidence snapshot. Before a write, the engine re-reads facts that can change. A policy update may invalidate an outstanding approval. Replanning creates a new approval binding rather than reusing the old decision for a changed action.

Business objectives are separate from hard policy. A merchant may prefer exchanges or lower-cost shipping, but those preferences cannot override the user's requested outcome, consent, or constraints. Any future sponsored ranking or retention incentive requires explicit product treatment and appropriate disclosure.

## 9 Workflow state and completion semantics

The target workflow records receipt, validation, authorization, planning, approval, execution, verification, and completion as ordered events. The starter exposes the stable outcomes below and records intermediate steps in its event history. It executes short operations synchronously; it does not claim to implement a production durable worker engine.

| External status | Meaning | Caller action |
| --- | --- | --- |
| `needs_input` | Required capability fields are missing | Submit corrected input with a new key in the starter |
| `pending_approval` | A valid plan awaits a business operator | Poll the existing intent; do not resubmit a write |
| `succeeded` | The defined outcome was returned or verified | Use the result and receipt according to their semantics |
| `denied` | Authority, policy, constraints, or an operator prevents execution | Inspect the reason; obtain new authority or change the request only if appropriate |
| `failed` | A known error prevented completion | Follow the stable error code and documented recovery instructions |
| `verification_pending` | A write may have happened and its outcome is unresolved | Wait for reconciliation; do not create a replacement request |

For a read capability, success means the gateway obtained the permitted information under its freshness contract. For `returns.create`, success means the intended return record exists and matches the approved operation. It does not mean the customer shipped the product, the warehouse received it, or a refund settled.

The production contract should add a dedicated queued or running state when execution becomes asynchronous. It should also define cancellation carefully: canceling a task can stop future steps but cannot undo a completed external side effect. Reversal or compensation must be a separately authorized business operation.

### Receipts and evidence

A receipt identifies the intent, operation, resource, verifier, verification time, and provider reference. Production receipts must also include the relevant policy, workflow, and connector versions plus a bounded explanation of what was verified. Evidence should be sufficient for support and audit without exposing provider credentials or unnecessary customer data.

A receipt is an application assertion backed by captured evidence. It is not a cryptographic proof or settlement guarantee. Signed receipts, if later useful for agent-to-agent trust, require a separate key, verification, expiry, and revocation design.

## 10 Identity and trust

Three identities must remain distinct. The agent client identifies the software making the request. The customer principal identifies the person or account on whose behalf the request is made. The business operator identifies a person authorized to approve a business-side action. A brand may also authorize service-to-service workflows, which require their own grant type and resource boundaries.

The demo maps each fixed bearer key to a server-side principal. This provides a testable boundary but is not a customer consent mechanism. Demo operator keys are visible to the local console because all data and operations are fictional. Production mode is intentionally unsupported and must fail closed until a real identity integration exists.

For a live pilot, use an established authorization provider and short-lived, audience-bound access tokens. Persist a grant connecting tenant, client, customer, scopes, permitted resources, consent time, expiry, and revocation state. Resource ownership must be checked against trusted store data. A customer ID provided by an agent is a lookup hint at most, never proof of delegation.

OAuth security guidance recommends least-privilege and audience-restricted access tokens and requires PKCE for public clients using authorization codes. The production design should implement those requirements through the selected provider and test the resulting flow. [S1]

### Approval lifecycle

An approval binds the tenant, requesting principal, customer, capability version, normalized inputs, constraints, plan digest, policy version, affected resource, and expiry. The gateway authenticates the approving operator independently. An approval ID or plan hash is not a bearer credential and cannot by itself grant access.

Reapproval is required when the executable meaning changes. Approval cannot bypass customer ownership, a revoked customer grant, an exceeded fee ceiling, or a disabled capability. Repeated delivery of the same approval decision must return the existing state. Conflicting decisions after a committed action cannot undo the action.

Production operator roles should distinguish viewer, reviewer, policy editor, connector administrator, and workspace owner. High-impact exceptions may require a second reviewer. The first pilot should keep the role model small but enforce separation between policy publication and routine case review where practical.

### Credentials and external destinations

Connector credentials belong to the tenant's connector account and are retrieved server-side from a secret store. Never forward an incoming agent token to a downstream system as if it were a valid provider credential. If an MCP adapter is added, its authorization must follow MCP's resource-server model; MCP security guidance explicitly rejects token passthrough. [S2, S3]

The gateway must not accept arbitrary callback URLs, API endpoints, tool names, or credential destinations from an intent. A future webhook feature requires verified destinations, signing, replay protection, address validation, and an egress policy. Capability descriptions and retrieved content are untrusted data for any model that processes them.

## 11 Connector strategy and execution safety

Start with a direct connector for a single commerce system. Its adapter implements typed reads, a bounded return operation, a verifier, error classification, and reconciliation. Provider-specific behavior stays behind this interface. A generic “call any API” escape hatch would break the contract and is excluded.

Each connector operation needs a written contract: required permission, authoritative resource, allowed inputs, side effects, timeout, retry safety, idempotency support and retention, read-after-write behavior, rate limits, verification method, and compensation options. If the provider cannot distinguish duplicate writes or reveal enough state to reconcile, automatic retry is disabled for ambiguous outcomes.

The mock adapter stores both simulated provider data and gateway records locally. That lets the demo exercise deduplication, verification, and timeout handling deterministically. It does not reproduce a real network partition, eventual consistency, provider outage, or cross-system transaction. Those belong in the live-adapter test plan.

For Shopify, verify support at the exact mutation and API version used. Its published idempotency guidance applies to mutations supporting the relevant directive; it is not a blanket guarantee for every operation. The adapter must record the provider's retention and concurrency behavior and refuse unsafe retries after its guarantees expire. [S4]

Zapier or Pipedream can later provide reach into less common systems if the chosen integration exposes a stable operation identity, bounded permissions, and an observable outcome. Their completion acknowledgment must not replace business verification. Existing MCP servers can be upstream adapters only after each selected tool has an explicit schema, authorization mapping, failure classification, and verification strategy.

### Durable production execution

The pilot needs an operation ledger and a durable dispatcher or workflow service. Write a durable intent before dispatch; use an outbox or equivalent transaction boundary so accepted work is not lost between database commit and job submission. Workers claim operations safely, persist progress, and reconcile interrupted work. External APIs and model calls live outside deterministic workflow logic.

Temporal is a reasonable planned orchestration option for approval waits, retries, timers, and recovery. Its Activities can be re-executed after failures, so they still require idempotent or otherwise safely reconciled external operations. Adopting a workflow engine does not create exactly-once effects in arbitrary third-party systems. [S5]

## 12 Caching routing and traffic control

The first cache is exact and structured. Its key incorporates tenant, customer or authorization scope, capability and version, canonical validated inputs, and policy version. The service authenticates and authorizes the request before reading a private cache entry. A cache hit cannot bypass a newly revoked grant or changed ownership.

Only read capabilities are cacheable. Return creation, approval decisions, and receipts are durable records rather than reusable response-cache entries. Replaying an idempotency key returns the same logical operation; that behavior is separate from caching a fresh read request. The distinction must remain visible in metrics.

The starter defaults to a 30-second local cache TTL and reports `as_of` and `freshness_ttl_seconds` in read results. Its read receipt distinguishes `authoritative_read` from `cached_read`; mutation receipts use `verified`. Production freshness is capability-specific: product descriptions may tolerate more staleness than order status, stock, or account permissions. Responses should eventually identify an explicit expiry where applicable. Writes invalidate dependent cached resources. Policy publication changes the namespace or invalidates entries. Grant revocation is checked directly and must not wait for content TTL expiry.

Routing selects among reviewed adapters that satisfy the same capability contract. The initial route is fixed. Later routing can consider availability, cost, latency, quota, and required freshness. It cannot route around missing permissions, weaker verification, or a customer's constraints. Every selection records a reason and version.

### Fairness and abuse

The starter defaults to 120 requests per authenticated local principal per minute and returns `Retry-After` on throttling. Approval expiry defaults to 900 seconds. These settings are configurable for local tests. The pilot adds shared limits across instances, tenant budgets, separate read and write concurrency, provider quota tracking, and bounded pending approvals. Polling a known intent should cost less than submitting new work but must still be controlled.

Treat retries, abusive new idempotency keys, expensive search terms, and excessive approval creation as different patterns. Use backpressure before queues grow without bound. One tenant's provider outage must not occupy all workers or exhaust other tenants' budgets. Authentication failures should have a separate edge limit that does not require creating arbitrary in-memory keys for attacker-controlled identities.

## 13 API surface and response conventions

| Method and path | Caller | Purpose |
| --- | --- | --- |
| `GET /healthz` | Local health check | Basic process health |
| `GET /v1/capabilities` | Authenticated principal | Discover supported outcomes and schemas |
| `POST /v1/intents` | Agent | Submit one structured outcome request |
| `GET /v1/intents/{id}` | Owning agent or tenant operator | Retrieve current outcome and trace |
| `GET /v1/intents` | Operator | List the tenant's journeys |
| `POST /v1/intents/{id}/approval` | Operator | Approve or deny the bound plan |
| `POST /v1/intents/{id}/reconcile` | Operator | Check an unresolved operation |
| `GET /v1/policies` | Operator | Read active policy |
| `PATCH /v1/policies` | Operator | Publish a version-checked policy edit |
| `GET /v1/metrics` | Operator | Read local operational counters |

An intent response contains its ID, capability, status, validated input, constraints, plan, policy version, approval details, result, receipt, error, timestamps, and events. The generated OpenAPI specification is the source of truth for the runnable endpoints. The console uses the same API rather than a private execution path.

Malformed requests fail at the HTTP layer. Stable business denials and waiting states are represented in intent records so they remain inspectable. A reused idempotency key with a different request returns conflict. Unauthenticated and unauthorized callers receive appropriate errors without revealing another customer's record. Limits return 429 with retry guidance.

Production list endpoints need pagination and filters. Responses should carry a trace ID; errors need stable machine-readable codes, a safe explanation, and a permitted next action. Avoid returning provider exception bodies, raw tokens, or stack traces. Event delivery, streaming, webhooks, SDK generation, and bulk operations are outside the starter.

## 14 Data and tenant isolation

The minimum durable model contains tenants, principals or grants, capabilities, policy versions, intents, plans, approvals, operations, connector results, verification evidence, events, and idempotency records. Provider resources remain in the provider; only necessary snapshots and references should be stored locally.

Every tenant-owned record carries `tenant_id`. Every customer-specific intent also carries the delegated customer and requesting principal. Unique operation and idempotency constraints include the proper tenant scope. Retrieval methods require an authenticated context; they must not expose an unscoped repository helper to route handlers.

SQLite is suitable for the local single-process demonstration. The production plan uses PostgreSQL with migrations, indexed tenant filters, transaction boundaries, and defense-in-depth row isolation where appropriate. Redis may hold shared rate counters and disposable caches. Neither Redis nor an in-memory queue is the source of truth for accepted writes or approvals.

The pilot should retain the minimal content needed to operate and investigate. Proposed starting defaults are 30 days for detailed payload traces and 90 days for redacted operational events, subject to the merchant's needs and applicable obligations. These are product settings to agree during onboarding, not a legal retention determination. Deletion must account for backups and any evidence that must be retained for an active case.

## 15 Operator and developer experience

The console should open with actual journey counts and a clear environment label. It must distinguish mock provider data from a live connection. Operators can inspect journeys, review pending approvals, examine an exact plan and policy version, reconcile ambiguous outcomes, and edit the supported policy fields with an expected version.

The intent playground includes repeatable scenarios: product search, order tracking, an eligible return, an out-of-window return, another customer's order, missing input, and a committed write followed by timeout. A replay control reuses the exact submitted payload and key. A separate fresh-request control creates a new key. These actions must be visually distinct.

A journey detail shows status, input, constraints, decision, approval, events, result, and receipt. It should use stable language for waiting and uncertainty. An empty or failed API response produces an explicit state rather than placeholder success numbers. Color is secondary to text labels, controls are keyboard accessible, and approval buttons are disabled while a decision is in flight.

Developers need a short quickstart, generated API documentation, example requests, a connector interface, meaningful tests, and a clear list of missing production controls. Integrating the first capability should not require reading the whole codebase. Integration errors should explain which field or scope is missing without exposing private internals.

## 16 Observability outcome measurement and evaluation

An event records the intent, tenant, actor, stage, timestamp, relevant version, safe decision reason, and operation reference. Production instrumentation adds end-to-end traces across gateway and connector calls. Logs must exclude bearer tokens and redact sensitive fields. A trace is operational evidence, not a permanent transcript of all customer conversations.

The primary outcome metric is **verified fulfillment rate for eligible authorized requests**. Its denominator excludes malformed traffic and requests the policy correctly denies, while denial and malformed rates are reported separately to prevent flattering the headline metric. Report success by capability, tenant, agent client, connector, and policy version.

Supporting metrics include time to verified outcome, p50 and p95 machine latency, operator wait time, human touches per outcome, unresolved writes and their age, verified duplicates, unauthorized execution attempts, cache hit rate, provider calls per outcome, throttling, and total cost per verified outcome. Cache hits are useful only if the result remains correct and authorized.

Cost per outcome includes model inference if introduced, connector fees, infrastructure, and operator minutes. Product analysis must count unsuccessful and unresolved work rather than attributing all spend to successful requests only. Margin and price assumptions stay explicit until measured.

### Evaluation set

Maintain a versioned suite of normal cases, boundary conditions, stale plans, permission failures, and injected provider failures. Core cases include another tenant's ID, another customer's order, zero fee ceiling, expired return window, missing reason, altered approval hash, expired approval, policy changes, repeated key, changed payload under the same key, concurrent duplicate requests, timeout before write, timeout after write, malformed provider output, and unverifiable success.

The release gate is zero known unauthorized writes, zero data leaks in the isolation suite, zero duplicate effects in the supported retry cases, and correct handling of every declared state. These are test gates, not claims that real-world risk can be reduced to zero. Track coverage and counterexamples as connectors expand.

For an optional future model, evaluate capability selection, schema extraction, abstention, prompt injection resistance, and preservation of constraints separately from execution. A model's apparent confidence must not authorize a write. Use held-out merchant examples and newly discovered failure cases; do not evaluate only on prompts used to develop the policy.

## 17 Optimization without uncontrolled behavior changes

Optimization begins with human analysis of traces. A repeated missing field may justify clearer capability descriptions. A frequently stale read may justify a shorter TTL. A high manual-review rate may reveal a policy gap or a workflow that should remain manual. These are specific hypotheses to test.

Each proposed change has an owner, rationale, affected capabilities, expected benefit, evaluation results, rollout scope, and rollback condition. Run it against historical cases in shadow mode where possible. Publish to a small tenant-approved cohort before broad rollout, and watch safety and business metrics together.

The platform may later generate suggestions automatically, but policy and permission changes require explicit business approval. Outcome data from one tenant cannot be reused to reveal another tenant's private information. Shared learning should begin with generic failure categories and separately consented, redacted examples.

## 18 Reliability and performance targets

These numbers are **proposed pilot targets**, not observed starter performance or contractual SLAs. Measure them under a published workload, data size, concurrency, and provider conditions. Separate gateway overhead from provider latency and human waiting time.

| Target | Proposed pilot threshold | Measurement rule |
| --- | --- | --- |
| Gateway API availability | 99.5% monthly | Valid requests to the gateway; report provider dependency failures separately |
| Gateway overhead | p95 below 250 ms for simple authenticated reads | Excludes downstream network time; includes auth, policy, and persistence |
| Intent acceptance | p95 below 1 second for asynchronous writes | Measures durable acceptance, not task completion |
| Eligible read fulfillment | At least 95% in the agreed pilot cohort | Report stale and unauthorized responses as failures |
| Verified write fulfillment | At least 90% of eligible approved cases within the agreed window | Excludes human waiting only when separately reported |
| Ambiguous write triage | Every case visible immediately; owner assigned within one business hour | Human response target during staffed pilot hours |
| Duplicate prevention | All defined duplicate and retry tests pass | Evaluate concurrent, restarted, and provider-timeout paths |
| Isolation | All defined tenant and customer access tests pass | Test cache, lists, errors, events, approvals, and receipts |

Set request and response size limits, execution deadlines, queue capacity, retry budgets, and circuit-breaker thresholds before a live deployment. Capacity targets should follow measured pilot traffic. The starter's local behavior is not a benchmark for fleet-scale deployment.

## 19 Operations and production readiness

Deploy the first live pilot into a separate environment with managed secrets, TLS, restricted network access, database backups, structured logs, and an explicit on-call owner. Run migrations as a release step. Exercise restore procedures before storing irreplaceable work. Staging uses separate provider accounts and credentials.

Create runbooks for provider outage, token revocation, stuck approval, unresolved write, suspected unauthorized access, policy rollback, and reconciliation backlog. Operators need a clear escalation path when there is insufficient evidence to determine what happened. Disabling new writes should preserve the ability to inspect and reconcile existing work.

A deployment must not silently reinterpret in-flight plans. Pin workflow and connector versions or explicitly migrate safe states. Database and workflow changes need rollback-compatible handling of accepted operations. Recovery tests must include a crash between provider success and local confirmation.

The local repo should bind to loopback, use fictional records, and reject a non-demo setting until production authentication and connectors are implemented. Do not expose the starter publicly and present its fixed keys as real security. Its value is a working, inspectable execution model and a foundation for the next phase.

## 20 Commercial validation and experiment plan

Run discovery alongside implementation. Ask technical and customer experience leaders about the last difficult external-agent or automation request, where it entered, what broke, who fixed it, how often the issue occurs, and what budget owns the work. Ask for specific examples and operational data before presenting the full platform vision.

The first experiment is a concierge pilot with one merchant and a consenting agent-developer partner. Select one read and one write outcome. Compare the existing path with the gateway on completion, elapsed time, staff touches, provider calls, and errors. Where traffic is low, use agreed synthetic cases for safety testing and report real customer usage separately.

The second experiment tests reuse. Onboard a second merchant to the same capability contract and record adapter work, policy setup time, and custom exceptions. If most implementation must be rewritten, the abstraction or chosen customer segment is too broad. A successful demo for one store does not establish repeatable onboarding.

### Pricing hypothesis

Test a paid setup or pilot fee plus a recurring platform minimum and usage tied to verified outcomes. Treat any numeric price as a discovery hypothesis until a buyer accepts it. Avoid charging retries as separate successful outcomes, and disclose charges for human intervention or expensive connectors. A clear denominator matters more than an elaborate pricing model.

The initial buyer is likely a technical owner working with customer experience operations; validate which group actually controls budget. The commercial pitch should connect to a measurable operational problem. “Agent readiness” alone may be too abstract if the merchant has little current demand.

### Go and no-go evidence

Continue when at least one merchant pays for a narrowly defined pilot, one outside agent integration sends useful consented traffic, safety gates pass, and the operating benefit is visible. Expand only when a second merchant reuses the same core contract with acceptable onboarding effort.

Pause or change the wedge if traffic is almost entirely hypothetical, merchants value only a cheap static catalog, delegated account access cannot be made practical, or operator cost dominates the outcome's value. A narrower integration product may be more viable than a broad gateway in that situation.

## 21 Delivery plan and ownership

The sequence below assumes two founders working full time and access to a responsive design partner. Calendar ranges are planning estimates; release gates take precedence. Detailed tasks are in `roadmap.md`.

| Phase | Estimated duration | Primary work | Exit gate |
| --- | --- | --- | --- |
| Local foundation | Starter provided; several days to review and extend | Exercise core semantics and agree capability contract | Demo cases, tests, and limitations understood |
| Customer validation | 1 to 2 weeks, overlaps engineering | Discovery, pilot scope, agent-side distribution | Named buyer, operator, technical owner, and consented cohort |
| Production foundations | 2 to 3 weeks | Identity, Postgres, workers, secret handling, tracing | Auth, isolation, recovery, and deployment gates pass |
| First live adapter | 2 to 3 weeks, partly parallel | Reads, return creation, verification, provider failure tests | Safe live sandbox execution and merchant approval |
| Controlled pilot | 2 to 4 weeks | Limited traffic, daily case review, outcome measurement | Paid value demonstrated with acceptable operating burden |
| Reuse and expansion | After pilot evidence | Second merchant and demanded protocol adapter | Repeatable onboarding and stable safety metrics |

One founder should own the capability contract, identity boundary, operation ledger, and reliability. The other should own connector integration, operator experience, agent-side integration, and discovery. Both review policy changes and high-risk execution semantics. This is an initial allocation, not a requirement that one person owns every component permanently.

## 22 Risks and unresolved decisions

| Risk | Consequence | Mitigation or decision trigger |
| --- | --- | --- |
| Agent demand arrives slowly | Broad platform has weak near-term value | Start with an agent partner and measured workflow demand |
| Existing providers add similar endpoints | Thin access layer becomes interchangeable | Demonstrate reliability, policy control, and cross-system value |
| Delegated identity is hard to onboard | Customers cannot use private capabilities safely | Validate consent flow before investing in many connectors |
| Provider cannot reconcile writes | Duplicate or unresolved effects | Restrict capability, require manual review, or change provider path |
| Merchant policies are ambiguous | Unpredictable outcomes and review burden | Convert a narrow policy into explicit reviewed rules |
| Human review remains frequent | Poor margins and slow fulfillment | Measure reason codes and limit scope to repeatable cases |
| Model interpretation changes meaning | Wrong capability or weakened constraints | Structured contracts, strict validation, independent policy enforcement |
| Protocol churn consumes time | Features delay customer validation | HTTP core first; add a version-pinned adapter for actual demand |
| Cache or telemetry crosses tenants | Customer data exposure | Scoped keys, authorization before cache, redaction, isolation tests |

Before the live pilot, decide the exact merchant and provider account, the external-agent distribution path, the delegated authorization provider, the first write operation, the fee and currency model, the verifier's source of truth, the supported retry horizon, and the operator's staffing and escalation commitments.

Before expanding, decide whether the durable competitive asset is the connector library, verified-outcome operations, merchant policy distribution, agent traffic, or a combination supported by evidence. The initial product should collect the data needed to answer that question without assuming a network effect.

## 23 Acceptance and handoff

The starter is ready for founder review when a fresh local setup runs without paid services, the console shows real local state, and the documented examples exercise success, denial, missing input, approval, replay, and ambiguous-write reconciliation. Tests must verify the trust and side-effect boundaries rather than only checking that endpoints return 200.

The starter is not a live-pilot launch approval. Production identity, real adapter verification, durable worker recovery, shared limits, secure deployment, backups, and operational ownership remain explicit gates. Mark a feature implemented only after the relevant code and verification exist.

The handoff should include the repository, quickstart, this PRD, architecture decisions, roadmap, generated API reference, test instructions, and an honest list of integration gaps. The next build milestone is a safe end-to-end integration with one real business and one real agent client.

## 24 Technical references

The references below support protocol and infrastructure facts. Product choices, commercial hypotheses, thresholds, and schedules in this PRD are proposed requirements. Documentation was checked on November 13, 2026; pin the chosen protocol and provider API versions during implementation.

- **S1 OAuth security:** IETF RFC 9700, *Best Current Practice for OAuth 2.0 Security*. Supports the audience, privilege restriction, and PKCE guidance. <https://www.rfc-editor.org/rfc/rfc9700.html>
- **S2 MCP authorization:** Model Context Protocol authorization specification, revision 2026-07-28. Supports the resource-server authorization model and protected-resource discovery design for a future MCP adapter. <https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization>
- **S3 MCP security:** Model Context Protocol security best practices. Supports credential separation and the prohibition on token passthrough. <https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/security_best_practices>
- **S4 Provider idempotency:** Shopify, *Implementing idempotency*. Its scope is the supported GraphQL Admin API mutations and versions described by the provider. <https://shopify.dev/docs/apps/build/apis/graphql-admin/implementing-idempotency>
- **S5 Workflow retries:** Temporal, *Activity Definition*. Supports the requirement to make Activities safe for repeat execution. <https://docs.temporal.io/activity-definition>
- **S6 A2A protocol:** Agent2Agent specification v1.0.0. Defines Agent Cards and task interaction semantics; the starter is not an A2A implementation. <https://a2a-protocol.org/v1.0.0/specification/>
- **S7 Protected resource metadata:** IETF RFC 9728. Defines metadata for OAuth protected resources. <https://www.rfc-editor.org/rfc/rfc9728.html>
