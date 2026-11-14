# Next implementation brief

Use this brief with a coding agent after reviewing the PRD and selecting one pilot merchant. It is the next build stage, not a description of functionality already shipped.

## Objective

Evolve Agent Gateway from the local reference implementation into a controlled, single-merchant pilot for customer-owned order reads and approved return creation. Preserve the public intent contract and deterministic authorization boundary. Keep the local mock demo available.

## Stage 1 Separate the commerce system

Refactor catalog reads, order reads, ownership resolution, return eligibility inputs, mutation execution, and return verification behind typed connector ports. Create an independent fake provider service with a separate database so integration tests cross an actual HTTP boundary. Simulate success, timeout before write, timeout after write, stale reads, duplicate delivery, provider conflict, malformed evidence, and temporarily unavailable verification. Do not claim the local SQLite transaction covers the provider write.

Acceptance: a process crash after the provider commits and before the gateway records its result does not create a second return; the restarted gateway recovers the same operation by its stable provider reference or idempotency key. If the provider cannot establish what happened, the intent stays unresolved and visible to an operator.

## Stage 2 Add production identity and data isolation

Choose the pilot's actual identity provider. Implement authenticated merchant operators and a delegated customer session that binds an agent client to a verified customer, tenant, scopes, resource limits, expiry, and revocation. Integrate the established OAuth provider; do not implement an authorization server from scratch. Validate issuer, audience, signature, token lifetime, scopes, and delegation boundaries. Keep upstream connector credentials separate from incoming client tokens.

Move gateway state to Postgres using migrations. Add tenant-scoped queries, database constraints, operation uniqueness, and isolation tests against the actual database. Use safe connection pooling and a secret manager. Never accept tenant or customer identity asserted in the intent body.

Acceptance: a different customer, tenant, revoked delegation, expired token, wrong audience, or agent role can neither read the protected result nor approve a plan. Cached responses pass the same current authorization checks. A policy or approval scope change cannot expand a previously approved action.

## Stage 3 Add one live provider

Implement a direct connector for the pilot's real commerce system in a sandbox/test shop first. Pin an API version. Document the exact scopes, ownership mapping, supported operations, cost/rate limits, idempotency support, and authoritative readback method for each operation. If a particular mutation lacks adequate deduplication or reconciliation, keep it in manual execution until a safe design is validated.

Do not substitute refund issuance for return creation. Preserve the customer's maximum authorized fee and make currency explicit. Handle return-line-item eligibility and quantities from the provider rather than assuming a whole-order return. Do not let the model select arbitrary provider endpoints or forward incoming bearer tokens upstream.

Acceptance: a tenant operator can connect only the intended test shop; test customer A cannot access customer B's order; plan values are drawn from current provider facts; approval performs only the approved mutation; and a provider read verifies the same resource and values before success.

## Stage 4 Add durable execution

Use a durable workflow engine or an outbox-backed worker system to separate HTTP submission from long-running work. Persist operation and approval state, implement bounded retries for classified safe failures, schedule reconciliation, and provide manual resolution for uncertain outcomes. Decide how worker deployment/versioning affects running workflows. Add backlog, retry, provider latency, and unresolved-operation alarms.

Acceptance: kill the API and worker at each boundary around an external write; restart them; verify the terminal result or visible unresolved state. Test duplicate webhook delivery, worker replay, late provider responses, and overlapping approvals. Reconciliation must not manufacture authorization or retry an uncertain mutation under a new key.

## Stage 5 Add the first agent transport

Implement the transport your first pilot client actually uses. If MCP, use the current official SDK and authorization specification, publish the capability-discovery and intent-execution tools, and preserve all server-side checks. If A2A, implement the pinned version's Agent Card, task lifecycle, binding, and authentication requirements. Do not label the custom REST endpoints as either protocol without conformance testing.

Acceptance: one independent client discovers capabilities, obtains the proper delegation, submits an intent, handles required input and approval, polls or receives updates, and verifies the final receipt. The transport cannot grant broader privileges than the HTTP service.

## Stage 6 Evaluate before adding a planner

Create a versioned scenario suite from consented, redacted pilot traces. Include unsupported requests, constraint violations, prompt injection in product text, identity confusion, stale policy, cross-tenant attempts, missing information, ambiguous writes, and correct refusals. Add a model only if measured input variability justifies it. It can propose typed plans and ask clarifying questions; deterministic code still owns authorization and execution.

Acceptance: shadow comparisons show an improvement on agreed outcome and cost metrics, no regressions in safety cases, and an operator-approved release with rollback. Do not change policy, prompts, or routes automatically based on short-term conversion alone.

## Delivery requirements

For each stage, update the PRD status matrix, API schema, tests, and runbook. Report what works, how it was verified, and what remains a pilot blocker. Keep unrelated integrations, payments, refunds, autonomous negotiation, and broad marketplace functionality out of this increment.
