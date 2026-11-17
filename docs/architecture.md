# Agent Gateway architecture

This document explains the runnable starter and the intended production evolution. The product requirements are in `prd.md`. The starter is a deterministic business workflow service. It contains no language-model planner and does not run an autonomous agent.

**Expanded target architecture:** [Company agent behind an inbound agent protocol](company-agent-platform.md) defines the company-side runtime and all six product pillars; [website connections and testing](website-integrations.md) defines integration onboarding, connection readiness, capability bindings, and the lab. These supersede the narrower future-feature sequencing below, while the starter implementation description remains accurate. An inbound agent protocol is a core interface, but none is chosen yet: MCP and A2A are both acceptable (see the [integration log](devin/integration-log.md)). Whichever adapters exist call the same authorized service as REST; the optional MCP adapter is off by default. A bounded planner coordinates typed capabilities, while deterministic policy, approval, execution, and verification enforce authority. Website discovery, credentials, and published capability readiness remain distinct.

## 1 System boundary

An external agent asks for a supported outcome. The gateway owns validation, permission checks, business policy, approval binding, execution records, and verification. A connector owns the provider-specific mechanics. The provider remains the authority for business state.

```mermaid
flowchart TD
    A[External agent] --> B[HTTP capability API]
    B --> C[Identity and resource checks]
    C --> D[Policy and bounded plan]
    D --> E{Approval required}
    E -->|Yes| F[Operator decision]
    F --> G[Recheck and prepare operation]
    E -->|No| G
    G --> H[Typed connector]
    H --> I[Authoritative verification]
    I --> J{Outcome known}
    J -->|Yes| K[Result and receipt]
    J -->|No| L[Reconciliation]
    L --> I
```

Discovery is a separate read path: the agent fetches available capability schemas before submitting an intent. Every API call authenticates independently. An approved plan is not a substitute for a valid credential or resource authorization.

## 2 Starter components

| File or directory | Responsibility |
| --- | --- |
| `gateway/app.py` | FastAPI routes, HTTP authentication dependencies, body-size limit, OpenAPI, static console |
| `gateway/models.py` | Strict request models, capability inputs, response schemas |
| `gateway/auth.py` | Fixed demo principal mappings and local rate limiting |
| `gateway/config.py` | Demo settings, cache TTL, approval TTL, request and log limits, database location |
| `gateway/limits/` | Per-principal and per-tenant request windows, bounded in-flight writes per tenant, fail-closed writes when the limit store is unavailable |
| `gateway/observability/` | Request ids (`X-Request-ID`), redacted JSON access logs |
| `gateway/engine.py` | Capability discovery, policy, intent lifecycle, cache, approval, operation preparation, reconciliation |
| `gateway/commerce/` | Typed connector contract, per-tenant read/write/verify bindings, demo and HTTP connectors |
| `gateway/connectors.py` | Legacy aliases of the contract's outcome classes |
| `gateway/db.py` | SQLite schema, transactions, fixture seeding, canonical JSON |
| `gateway/static/` | Same-origin operator console and agent playground |

The demo uses SQLite for both gateway records and simulated commerce state. Read capabilities access those fixture tables. The connector abstraction focuses on the write and verification boundary. When adding a live provider, introduce adapter methods for reads and ownership evidence rather than replacing local SQL piecemeal throughout the engine.

The process uses an application lock and SQLite transactions. Its request limits are in memory and reset on restart; a shared store must implement `WindowBackend` and raise `LimiterUnavailable` when it cannot decide, which rejects writes with `503 limiter_unavailable` while reads and reconciliation continue. Database-backed intents, operations, events, returns, and idempotency records persist across restart. There is no background worker, automatic scheduled reconciliation, production login, or distributed concurrency controller.

## 3 Actual persistence model

| Table | Key information | Integrity boundary |
| --- | --- | --- |
| `tenants` | Business name and current versioned policy JSON | Tenant ID |
| `products` | Fictional product facts and prices | Tenant plus product ID |
| `orders` | Fictional ownership, delivery state, and failure fixture | Tenant plus order ID |
| `intents` | Principal, customer, request digest, state, document | Unique tenant plus principal plus idempotency key |
| `events` | Ordered lifecycle facts | Tenant and intent lookup |
| `operations` | Stable connector key and operation state | One operation per intent |
| `returns` | Simulated provider result | Unique connector key and one return per tenant/order |
| `read_cache` | Cached permitted read response and expiry | Digest includes tenant, customer, input, capability, policy |

The single-return-per-order rule is a deliberate simplified fixture. Production returns need line items, quantities, already returned quantities, fulfillment references, and the provider's partial-return semantics. Do not carry the fixture's uniqueness assumption into a real adapter without reviewing that domain.

The demo keeps the current policy and pins its version in each intent. A production system should store immutable policy revisions with author, reason, effective time, and environment. An intent's recorded version must remain resolvable even after newer policies are published.

## 4 Request and operation identities

There are three distinct identifiers:

1. The caller chooses an `Idempotency-Key` for a logical request. Its scope is tenant and authenticated principal.
2. The gateway creates an intent ID that represents the durable journey and current result.
3. The gateway creates a stable operation ID used as the mock provider's idempotency key.

A canonical request digest detects reuse of the same key with changed payload. The implementation includes normalized capability input and the request envelope. Equivalent accepted defaults normalize before hashing. A new note or a changed constraint can therefore make a replay conflict rather than silently changing an existing operation.

A response cache is separate. A fresh read intent may reuse authorized cached data, but a write is never satisfied by a response cache. Replaying a write request returns its existing intent. A second request with a new key still faces business rules such as the fixture's existing-return check.

## 5 Approval and write path

The engine validates ownership and return rules, creates a deterministic plan, and computes a digest over the plan, tenant, principal, customer, input, and constraints. The approval stores that hash and an expiry. The operator endpoint requires operator credentials and the exact stored hash.

On approval, the engine checks expiry, current policy version, original delegation, ownership, eligibility, fee ceiling, and existing return state. It persists an operation and marks the intent `verification_pending` before crossing the side-effect boundary. That conservative status covers an interruption between preparation and recording the provider outcome.

The connector creates the mock return and then the verifier reads it by operation key. The verifier checks return ID, order, customer, operation key, fee, currency, and expected status. Only a matching record yields `succeeded`. A provider acknowledgment alone is insufficient.

The `ord_1004` fixture commits a return and raises an ambiguous-write exception. Its intent remains `verification_pending`. An operator reconciliation reads the committed return and completes the original intent. It never issues another create call.

A caller that must never cause a write, such as a lab preview, passes `plan_only=True` to `Engine.create`: the plan always waits for approval, even if approval is switched off while the plan is made. When the company refuses the connector itself, the intent or HTTP error names why with a stable code (`authorization_required`, `reauthorization_required`, `insufficient_scope`, `provider_throttled`) instead of `provider_conflict` or `connector_unavailable`; see [connector access errors](commerce-connectors.md#connector-access-errors).

If a prepared operation has no observable result, reconciliation leaves it pending. The starter deliberately has no generic automatic replay for this situation. The production adapter must distinguish safe retry, eventual-consistency delay, known rejection, and unknowable outcome using provider-specific evidence.

## 6 Boundaries that remain in production

Authorization checks occur immediately before dispatch. They cannot create an atomic transaction with a remote provider. A policy or order may change while a network call is in flight. A live integration needs provider preconditions, version checks, reservation semantics, or an explicitly documented point at which an authorized operation is committed. If the provider lacks those features, restrict the capability and define the residual race with the merchant.

The gateway must not claim global exactly-once execution. It can provide stable operation identities, durable records, safe retry policies, provider idempotency when supported, and reconciliation. That combination delivers a bounded guarantee specific to each connector's actual capabilities.

Temporal is a planned orchestration option, not a dependency of the starter. Its Activities may be repeated after a failure, which preserves the need for safe provider operations. See [Temporal Activity Definition](https://docs.temporal.io/activity-definition). A workflow engine does not eliminate the provider-success/local-confirmation gap.

## 7 Planned production topology

```mermaid
flowchart TD
    A[Agent clients and protocol adapters] --> B[API and authorization]
    B --> C[PostgreSQL ledger and outbox]
    B --> D[Redis limits and read cache]
    C --> E[Durable workflow dispatcher]
    E --> F[Connector workers]
    F --> G[Business systems]
    G --> H[Verifier and reconciler]
    H --> C
    I[Operator console] --> B
    B --> J[Traces and redacted events]
    F --> J
```

PostgreSQL is the source of truth for intents, approvals, immutable plan versions, operation identities, results, and audit events. An outbox bridges database acceptance and workflow dispatch. Worker queues enforce tenant fairness and connector concurrency. Redis contains disposable caches and counters. Secret storage and an authorization provider sit outside the diagram but are required dependencies.

A worker claims an operation using a durable lease or workflow task. It never treats a crashed lease as proof that a previous provider write failed. It reconciles before replaying an ambiguous operation. Shutdown, retry, cancellation, and migration paths must preserve this behavior.

## 8 Protocol adapters

The default API is REST with OpenAPI. The optional `mcp` extra now adds the official Python MCP SDK 2.3.0 Streamable HTTP adapter at `/mcp/`; see [agent integration](agent-integration.md). Its three typed tools use an in-process ASGI bridge to the same HTTP routes, preserving their authentication, permissions, limits, ledger and verifier. Every protocol message authenticates independently; operator credentials are refused. The endpoint is stateless and retains the SDK's localhost Host/Origin checks. The parent application starts/stops the MCP session manager in its lifespan. A2A is not implemented.

MCP transport support does not establish production identity or a model-driven company-agent runtime. The application still refuses non-demo mode. The customer token is forwarded only to the internal authorized AFI route, never to a provider connector. MCP request IDs are correlated with the existing persisted intent events through the HTTP request ID.

An MCP adapter can present a small set of business capabilities as tools while using the same engine. It must implement the protocol's authentication and transport requirements, including protected-resource discovery where applicable, audience validation, and separate downstream credentials. See [MCP authorization](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization) and [MCP security guidance](https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/security_best_practices).

An A2A adapter can publish an Agent Card and map the internal lifecycle to the selected A2A task model. The mapping needs deliberate handling of input requirements, authorization, waiting, cancellation, and artifacts. The existing HTTP status strings should not be relabeled as a claim of protocol conformance. See the [A2A v1.0.0 specification](https://a2a-protocol.org/v1.0.0/specification/).

## 9 Decisions and alternatives

| Decision | Reason | Revisit when |
| --- | --- | --- |
| Deterministic capability execution | Authority and result semantics are directly testable | A model can improve intake without changing the safety boundary |
| Python FastAPI | Typed JSON API and straightforward test setup | Measured throughput or deployment constraints justify a change |
| Plain JavaScript console | No frontend build step for the initial repo | Product complexity justifies a component framework |
| SQLite local ledger | Durable local demo without extra services | First live pilot requires concurrent workers and managed recovery |
| Direct first adapter | Precise control of retry and verification behavior | A managed connector can preserve the same operation contract |
| Manual reconciliation entry point | Makes uncertain outcomes visible and inspectable | Durable reconciliation workers and runbooks are implemented |
| Model and optimization deferred | First validate execution semantics and buyer value | A measured bottleneck has an evaluation set and rollout gate |

## 10 Extension sequence

First extract provider reads and ownership checks into the connector contract and add sandbox tests. Next replace demo identity with verified delegated authorization and operator login. Introduce PostgreSQL migrations and durable dispatch before enabling live writes. Add reconciliation scheduling, shared limits, secret management, and operational alerts. Finally integrate the protocol surface that the first real external-agent client needs.

Do not start by adding a general-purpose planning model. The difficult reusable asset is a trustworthy execution contract with observable results. A model can be evaluated against that contract once the underlying workflow is reliable.

## Optional local console knowledge chat

The opt-in console chat is a read-only retrieval-and-answer flow, not another business execution
engine. An authenticated operator in the local demo tenant asks a question. The service resolves
the prepared Stripe source server-side, invokes `afi_search_knowledge` through the actual MCP SDK
as the separately mapped demo customer agent, and records the returned cache status and citations.
It does not forward the operator credential to MCP or let question text choose identity, source,
URLs, capabilities or commands. Existing tenant/audience checks run on the shared retrieval route.

Only fresh answerable evidence is sent to a signed-in local Codex client for synthesis, in an
empty temporary working directory with shell, web, image, plugin and agent tools disabled.
The answer must cite IDs from the retrieved evidence. The displayed tool trace is measured by
AFI, never generated by the model. No-evidence/stale/conflicting responses avoid model execution.
The process is bounded and cancellable; requests do not create business operations. Transcript
state is local to the browser tab and disappears on reload/sign-out. This is local fixture
authentication and existing ChatGPT-account model access, not production multi-user hosting.
