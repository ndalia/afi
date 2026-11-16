# Bot 01 — Executable integration framework and commerce boundary

## Outcome

A merchant can connect a supported integration, test its permissions, map reviewed provider operations to gateway capabilities, and actually run those capabilities through the existing approval/execution/verifier service. Finish with executable adapters and an independent test provider, not an abstract connector interface alone.

Read `AGENTS.md`, the shared rules in [the assignment index](README.md), the current architecture, and [the website integration specification](../website-integrations.md). Coordinate with 00, 02, 03, 04, 05, 11 (website discovery), and 12 (connection lab). You are not alone; preserve others' edits.

## Ownership and integration points

Own `gateway/connectors.py`, new `gateway/commerce/` and `gateway/integrations/` execution modules, `tests/commerce/`, and `tests/fake_provider/`. Bot 11 owns website inspection; bot 12 owns the diagnostic test runner. Bot 05 owns provider-specific adapters under `gateway/providers/`. Bot 03 owns database schemas. Obtain an exclusive slot from 00 for engine/app/model/config/dependency edits.

Agree the connection record and API boundary before implementing. Bot 11's detected platform is a candidate with evidence, not an authenticated connection and not permission to invoke a provider. The connection lab calls this framework; it must not implement a second connector stack.

This framework is the company agent's downstream execution layer. The inbound agent-protocol company gateway (MCP or A2A, not yet chosen) is owned by 09 and the company-agent runtime by 14; do not confuse downstream MCP tool connectivity with the product's public inbound agent interface. Read [the company-agent platform specification](../company-agent-platform.md).

## Required connector types

| Path | Deliver in this assignment | Execution boundary |
| --- | --- | --- |
| Existing mock commerce | Preserve all local workflows behind the full typed read/write interface | Fictional SQLite fixtures |
| Independent HTTP provider | Complete reference adapter and separately running fake website/API | Separate process and provider database |
| Reviewed OpenAPI operation | Import a supplied schema as an untrusted draft, then execute only explicit approved mappings | Verified base origin and operation allowlist |
| Upstream MCP tools | Define the adapter registration/mapping contract and one fake upstream integration test | Explicit tool ID/schema/identity mapping; no arbitrary tool invocation |
| Managed workflow integration | Define a reviewed workflow operation contract and fake asynchronous execution test | Fixed destination, operation correlation, authoritative result query |

Do not promise that importing any OpenAPI schema or connecting any MCP server makes every action safe. Direct native APIs, MCP tools, and managed workflow runs need operation-specific authorization, retry classification, and verifiers. Provider-specific Zapier/Pipedream authentication and production adapters are separate integrations; the generic framework must support their contracts without pretending they are shipped.

## Connection and capability contracts

Propose these typed internal records to 00/03; names are design targets, not existing API guarantees:

- `Connection`: tenant, connection ID, website ID, connector type/version, verified provider account/store ID, environment (`fixture`, `sandbox`, `live`), credential reference, granted scopes, endpoint allowlist, status, last successful probe, and disable/revoke timestamps.
- `OperationDefinition`: stable operation ID/version, input/output schemas, required scopes, customer/resource ownership resolver, read/write classification, approval rule, deadline, retry policy, provider idempotency scope/retention, verifier definition, and supported environment.
- `CapabilityBinding`: gateway capability/version, connection ID, reviewed operation mapping, field transformations, currency/quantity semantics, policy revision, publication status, reviewer, and time.
- `ProviderEvidence`: connection/account/resource/operation IDs, observation time, source, normalized facts, response classification, and safe diagnostic summary. Never return credentials or raw private provider bodies.

A discovered/imported operation starts `draft`. A connection being authenticated does not automatically publish writes. Capability publication requires a reviewed binding, supported permissions, ownership mapping, test evidence, and a verifier. Credential rotation must retain accepted operations' account binding; it cannot silently move an unresolved mutation to a different provider.

## Concrete work packages

### 1. Extract complete provider reads

Move product search, permitted order retrieval, ownership facts, return eligibility, return creation, and authoritative reconciliation behind typed provider methods. Keep tenant/customer authorization in the application service and recheck trusted provider ownership facts before private reads/cache access and execution. The engine must stop directly querying fixture products/orders for connected providers.

Normalize product IDs, integer price/currency, timestamps, order status, fulfillment references, eligible line items, quantities, and current return state. Distinguish missing/unknown evidence from a negative eligibility decision. Do not expose the fixture's one-return-per-order rule as a universal provider rule.

### 2. Add explicit operation execution

Resolve `capability -> reviewed binding -> tenant connection -> fixed operation`. Validate normalized inputs before dispatch. Use server-resolved credential references, enforce endpoint/tool/workflow allowlists, and apply bounded response size/timeouts. Arbitrary URLs, method names, headers, executable templates, and scripts in intent bodies must not choose execution destinations.

Preserve the stable operation key through retry/reconciliation. Classify: known provider rejection without a write, proven pre-dispatch failure, possibly committed mutation, invalid response evidence, and temporary verification failure. An HTTP 200 or workflow acknowledgement is not fulfillment.

### 3. Add reviewed schema import

Support a bounded supplied OpenAPI document or a separately approved schema URL. Treat external references, servers, descriptions, examples, callbacks, and security declarations as untrusted. Do not fetch remote references automatically. List candidate operations with paths, methods, schemas, declared auth, and a warning when ownership/retry/verifier facts are unknown. Publish only approved operation mappings; never expose a generic `call_any_api` capability.

### 4. Build the independent fake website/provider

Provide a local storefront plus API with separate provider storage and accounts for tenant A/customer A, tenant A/customer B, and tenant B. Include products, tracked orders, eligible/ineligible return line items, and a reversible fictional test action. Supply seed/reset commands restricted to that fixture service. Make this runnable without live credentials.

Inject normal success, missing scopes, expired credentials, throttling, malformed data, timeout before dispatch, commit-then-timeout, eventual consistency, duplicate delivery, known conflict, and verifier outage. Record create attempts separately from committed effects so tests detect unsafe retries even if provider deduplication hides them.

## Milestones and handoffs

1. Contract PR: typed records, method signatures, errors, and test inventory agreed with 00/03/05/12.
2. Read PR: engine reads use adapters; existing local scenarios pass unchanged.
3. Execution PR: reviewed bindings plus direct HTTP reference adapter and operation verification.
4. Import/interoperability PR: schema draft import and fake MCP/workflow contract tests.
5. Recovery PR: independent-process fault tests and reproducible setup guide.

Do not stop after milestone 1. Without external credentials, complete all fixture/reference-adapter work and provide an exact environment/configuration checklist for bot 05.

## Acceptance tests

| Case | Required evidence |
| --- | --- |
| Connect fixture website/API | Verified account identity, granted scopes, normalized sample read, environment label |
| Execute a published read | Provider resource read through the same application service and timestamped receipt |
| Execute an approved return | Exact bound operation, one provider effect, authoritative matching readback |
| Import hostile schema | No remote-ref fetch, no credential leak, no implicit operation publication |
| MCP/workflow acknowledgement only | Remains pending until the operation-specific verifier establishes the result |
| Wrong customer/store/tenant | No private result, no cached leak, zero create attempts |
| Lost write response | Original operation reconciled; no blind second create attempt |
| Restart after provider commit | Same operation/provider reference recovered across independent databases |
| Connection revoked/disabled | New dispatch blocked; authorized historical inspection/reconciliation still possible |
| Unsafe/unmapped operation | Stable unsupported/manual-review result rather than arbitrary execution |

Run baseline tests plus actual cross-process HTTP tests. Deliver runnable commands, sanitized request/response examples, interface documentation, effect/attempt counts, and evidence classified as fixture versus actual provider sandbox. No production credentials or transactions belong in fixtures.
