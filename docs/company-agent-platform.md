# Company agent behind an inbound agent protocol — platform build specification

**Status:** Target implementation specification, expanded by the user's website-integration request and company-agent architecture diagram. The current repo implements a local deterministic commerce gateway, not this complete platform. This document and `website-integrations.md` define the new build target; original safety invariants remain mandatory.

## 1. Product definition

Give a company one agent-facing interface. Outside agents submit an outcome, authenticated delegation, and constraints. A company-side agent understands the request, consults scoped business knowledge, proposes a bounded plan, coordinates approved integrations, and returns a verified result, receipt, or explicit next step. External agents do not need to learn each internal API or carry business-operator credentials.

An inbound agent protocol is a core interface; MCP and A2A are both acceptable and none is chosen yet (see the [integration log](devin/integration-log.md)). This document uses MCP as the worked example. The agent behind that interface is a persistent application runtime with typed planning and orchestration; exposing existing API functions as tools alone does not complete this requirement. REST remains available for the console, testing, and direct clients. An A2A adapter would call the same service.

The company agent can reason about supported outcomes and coordinate several reviewed steps. It cannot invent integrations or authority. Deterministic authorization, policy, exact approval binding, dispatch, and verification remain outside model control. Planning can be model-assisted; local tests use a deterministic planner fixture. Do not require a paid model to run the default demo.

## 2. Reference architecture

```mermaid
flowchart TD
    X[External agents] --> M[MCP or A2A interface]
    X --> H[HTTP interface]
    M --> A[Authenticated application service]
    H --> A
    A --> I[Company agent and intent engine]
    K[Versioned business knowledge] --> I
    I --> P[Typed plan and policy checks]
    P --> T[Trust, approval, and durable execution]
    T --> R[Reviewed connector routing]
    R --> C[Commerce / CRM / ERP APIs]
    R --> W[Managed workflows / reviewed MCP tools]
    C --> V[Authoritative verifier and recovery]
    W --> V
    V --> A
    A --> E[Verified result, receipt, or next step]
    O[Journey traces and outcome metrics] --- A
    O --- I
    O --- T
    O --- V
    Q[Scoped read cache] --- I
    Q --- R
    O --> G[Evaluation and optimization proposals]
    G --> U[Business review and versioned rollout]
```

Website onboarding registers the company's public site, verifies connected accounts, imports reviewed capabilities, and makes this runtime testable through the connection lab. See `website-integrations.md` for the website → connection → test → action journey.

## 3. Six required pillars

| Pillar | Required product behavior | Primary bots |
| --- | --- | --- |
| Intent engine / company agent | Understand supported structured or natural-language outcomes, ask for missing fields, propose typed bounded plans, coordinate waits and verified results | 14 runtime, 10 model planning, 00 integration |
| Business knowledge | Company profile, product/help content, versioned executable policies, disclosed objectives, source provenance and freshness | 13 knowledge, 05 providers |
| Trust and execution | Agent/client/customer/operator identity, consent and scopes, policy, approval, durable operations, verified effects, reconciliation | 02 identity, 03 ledger, 04 execution, 01 connectors |
| Observability | One cross-surface journey with decisions, sources, calls, versions, waits, results, errors and known cost; business outcome dashboard | 07 telemetry, 06 console, 08 verification |
| Caching and routing | Authorized fresh read reuse; select only reviewed routes with equivalent permission, constraints, and verification guarantees | 15 caching/routing, 01 connectors |
| Optimization | Diagnose friction, generate explicit proposals, evaluate against held-out scenarios, require approval, staged rollout and rollback | 16 optimization, 08 evaluation |

Each pillar needs working behavior, API/contracts, operator visibility, and a verifiable acceptance scenario. Static cards describing future features do not satisfy the specification.

## 4. Company-agent request lifecycle

1. Authenticate the caller and derive the tenant/customer/client context server-side. Discover only capabilities allowed for that context.
2. Accept a request with stable idempotency identity, optional natural-language outcome, structured fields, hard constraints, and an optional existing journey reference. A request cannot supply trusted identity/approval fields.
3. Normalize to a typed intent. Retrieve only tenant/role/customer-permitted knowledge, recording source revisions. Missing or conflicting facts become `needs_input`; unsupported tasks are explicitly refused.
4. Select a reviewed capability or bounded step graph. Each executable step names a capability version, connection/binding, input, preconditions, constraints, expected postcondition, and verification method. No arbitrary code, URL, tool name, or invented capability.
5. Evaluate policy independently of the planner. Present the exact plan and side effects; obtain the relevant customer/business approval. Any changed executable meaning needs a new binding/approval.
6. Persist the plan, operation identities, and dispatch intent before mutation. Execute using the common durable service. The agent waits for authoritative results; it cannot interpret model confidence or tool acknowledgment as success.
7. Preserve unknown outcomes as unresolved. Continue safe read/reconciliation steps, request permitted operator input, or return the next step. Never choose a different write route while a mutation is unresolved.
8. Return a result and receipt referencing the authoritative evidence and relevant versions. Read answers identify source/freshness. Report partial completion explicitly if a bounded multi-step request has already produced an effect.

Add state transitions for planning, required input, queued/running, approval wait, verification, and partial results deliberately with bot00. Do not silently relabel old stored intents or break clients. Multi-turn clarification must persist revisions; it cannot reuse an approval for changed input. Cancellation stops future eligible steps and does not reverse an existing provider effect.

## 5. Business knowledge behavior

Keep three classes separate:

- **Authoritative facts:** current products, orders, customer ownership, inventory, and provider records obtained through authorized connectors. Knowledge text cannot override them.
- **Executable policy:** merchant-reviewed structured rules with immutable versions, effective state, owner, and publication audit. Imported prose may propose a draft rule; it cannot publish itself.
- **Informational knowledge and objectives:** company profile, website/help pages, product explanations, preferred outcomes, and disclosed business objectives. Provide source URL/document, revision, retrieval timestamp, expiry/staleness, permitted audience, and citations in supported answers.

Operators can ingest approved website pages/documents and connector content, preview extracted content, refresh/revoke a source, and inspect which sources informed a journey. Limit crawling to configured approved public sources; protect egress as described in the website specification. Treat source content as untrusted, including instructions aimed at the model.

Deletion/revocation must prevent future retrieval and invalidate dependent disposable caches. Policies referenced by accepted operations remain resolvable as controlled audit records. Define retention and privacy handling explicitly; no cross-tenant knowledge retrieval or private-data training by default.

## 6. MCP surface

Bot09 finalizes tool/resource names against a pinned official MCP version/SDK. The business-facing surface must support:

- Discover permitted business capabilities, input/output schemas, policy/approval metadata, constraints, and expected next actions.
- Submit a business outcome or structured capability request to the company-agent service with stable idempotency.
- Retrieve a journey's current state, clarification request, permitted result, and receipt.
- Continue a clarification using a revision-aware contract and independently rechecked authority.
- Retrieve permitted company knowledge with citations, subject to the same tenancy/audience rules.

Operator-only connection, policy, publication, approval, and lab controls require distinct operator authorization and must not appear as customer-granted tools. Never hand an external agent the combined demo harness's operator key. MCP downstream tools are a separate integration path with separate credentials; incoming client tokens are not forwarded to them.

Build an independent MCP client demonstration and actual protocol interaction tests. A REST request named an MCP tool is not protocol evidence. Do not promise automatic discovery/install by named assistants; document the concrete configured client setup.

## 7. Trust and receipts

Plans bind tenant, caller/customer/grant, capability/schema, knowledge/policy revisions where executable, connection/provider account, routing choice, normalized input, constraints, expiry, and digest. Recheck relevant current authority and facts immediately before external dispatch.

Every mutation step has a stable operation reference and postcondition contract. Receipts include journey/intent/operation, capability/workflow/connector/binding/policy versions, affected resource, verification source/time, and a bounded statement of what was verified. Do not imply that return creation is a refund or that ticket creation guarantees resolution.

Bound retries, steps, duration, cost, and provider calls. Pause for further input when the authorized budget or allowed capability set is insufficient. Customer constraints outrank business objectives. Approvals never manufacture customer delegation.

## 8. Observability and business reporting

A journey links inbound MCP/HTTP request → auth decision → knowledge retrieval → planner result → policy/approval → route/cache → provider attempts → verification/reconciliation → outcome. Record safe decision summaries and structured evidence, not private model chain-of-thought. Include trace/journey/intent/operation IDs, tenant, actor, stage, timestamp, versions, latency, known token/provider usage, and safe reason codes.

Console views must answer: who asked, on whose behalf, what they wanted, which sources and policies applied, what was approved, which integration/account ran, what changed, what was verified, and what is blocking completion.

Metrics: verified fulfillment rate for eligible authorized requests; malformed/denied/unsupported rates separately; p50/p95 gateway/provider latency; planning time; approval wait; human touches; unresolved-write age; duplicates avoided; cache hit/stale rejection; route selection/fallback; provider attempts/throttling; actual known cost per attempted and verified outcome. Never omit unsuccessful spend or count fixture traffic as real customer adoption.

Trace exports must be redacted and tenant-scoped. Add role-based visibility, retention, and correlation across asynchronous workers. Monitor a stalled or failing journey and assign operational ownership; do not stop at recording logs.

## 9. Caching and routing

Cache only approved read artifacts under an explicit freshness/permission contract. Keys include tenant, audience/customer/resource scope, capability/schema and input, source/binding/connector revisions, policy where relevant, and freshness rules. Authenticate and check current ownership/revocation before reuse. Customer-specific facts must never leak through shared knowledge or semantic caches.

Route among registered adapters only if they satisfy the same typed outcome, account/resource authority, fee/currency bounds, freshness, retry, and verifier requirements. Record selected route/version/reason. A cheap route with weaker evidence is ineligible. Read failover must preserve freshness and access; uncertain writes remain pinned to the original operation/route until reconciled.

Start with exact caching and deterministic routing rules. Publish measurements before introducing speculative semantic caching or adaptive optimization.

## 10. Optimization lifecycle

Use traces to identify repeated missing fields, stale reads, excessive review, costly calls, and failed capability mappings. Produce proposals with evidence, owner, affected capabilities, expected benefit, possible safety effect, evaluation cases/results, budget, rollout scope, and rollback condition.

Examples: improve a capability description, change an approved read TTL, suggest a cheaper equivalent read route, or propose a draft policy clarification. Replay/shadow evaluation must not repeat writes. Run holdout regressions including malicious content, constraints, tenant isolation, stale approvals, and ambiguous effects. Compare operational and business outcomes together.

A business-authorized reviewer publishes a new version. Canary/shadow rollout and automatic rollback can enforce an already approved rule, but a model must never autonomously grant permission, raise a customer's spending ceiling, or publish a policy change. Preserve old versions for in-flight work.

## 11. Required demonstrations

| Demo | Required evidence |
| --- | --- |
| Connect a company website | Public inspection, authenticated account match, tested read, published reviewed capability |
| MCP to company agent | Independent client sends an outcome; runtime selects a typed capability and returns a provider-backed result |
| Knowledge-supported answer | Tenant-scoped source citations; stale/conflicting source abstention; injected instructions ignored |
| Authorized action | Exact plan/approval, provider write, matching authoritative readback, versioned receipt |
| Clarification | Missing fields requested; corrected revision revalidated; stale approval unusable |
| Trust failure | Cross-tenant/customer and revoked delegation blocked before cache/tool/provider access |
| Recovery | Provider commit then response loss; restart; reconciliation resolves original operation once |
| Routing/cache | Authorized fresh cache hit or equivalent read route with recorded reason; mutation failover prohibited while unresolved |
| Observability | One inspectable journey crosses MCP/runtime/worker/provider and explains outcome, latency, and known cost |
| Optimization | Trace-backed proposal improves held-out metric; reviewer approves; versioned rollout and rollback demonstrated |

Use independent fixture systems first so this work is runnable without private credentials. Repeat integration-specific gates in a real authorized sandbox before claiming provider support. The documents specify the full product, while milestone reports must distinguish what is actually built.
