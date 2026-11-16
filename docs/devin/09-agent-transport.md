# Bot 09 — Core MCP company gateway and independent agent clients

## Outcome

An independent developer can connect an agent to a website-backed gateway, discover the tenant's enabled capabilities, submit a task, handle required input/approval/uncertainty, and inspect a verified result. Deliver the core inbound agent-protocol interface (MCP or A2A; the protocol is not yet chosen) through which outside agents call the company agent, plus a working HTTP client for direct integration and diagnostics. An inbound agent protocol is a required company-agent surface, not a later optional wrapper. Until the owner chooses, only an off-by-default MCP adapter may land; A2A remains equally acceptable. Read [the company-agent platform specification](../company-agent-platform.md) alongside the website integration specification.

Follow `AGENTS.md`, [shared rules](README.md), [website integration specification](../website-integrations.md), and the API/schema contracts owned by 00. Coordinate customer delegation with 02, connector execution with 01/05, lifecycle with 04, and test-site interoperability with 11/12. You are not alone; preserve others' changes.

## Ownership

Own `gateway/transports/`, `tests/transports/`, `examples/clients/`, and `docs/agent-integration.md`. Shared route, schema, dependency, auth, and model changes require 00's coordination. The external-agent client must never receive the operator credential or provider secret.

## Deliverable 1 — Standalone HTTP client

Build a small runnable client using the published OpenAPI/HTTP surface and ordinary external credentials. Keep it separate from the existing combined agent/operator demo harness. Provide a local test against the fake website and a configuration path for the authorized sandbox gateway.

Required behavior:

1. Connect to an explicitly configured gateway origin; show environment and business identity. Do not assume a public website automatically hosts a gateway or that public site discovery establishes trust.
2. Obtain/use the provider-supported customer delegation from 02. Persist no unnecessary secrets and redact credential values from output.
3. Fetch capabilities and input/output/version metadata. Only enabled authorized capabilities are actionable; missing connection/scope/support becomes a useful setup result.
4. Submit `products.search`, `orders.track`, and `returns.create` with exact typed inputs and customer constraints. No arbitrary API URL/tool name execution.
5. Keep the idempotency key stable for retry of one logical submission. Record the request fingerprint and returned intent ID. Changed inputs require a new logical request/key.
6. Handle `needs_input` by showing named fields and collecting corrected values; no guessed order/customer/consent. Preserve revision semantics agreed with 00.
7. Handle approval waiting by polling the same intent at bounded intervals following retry guidance. The client does not approve its own plan.
8. Handle `verification_pending` by reporting uncertainty and tracking the existing intent. Never create a replacement write because a response was lost.
9. Display receipt semantics: read freshness versus verified return creation. A return record does not imply refund, shipping, or settlement.
10. Report non-disclosing authorization failures, rate limits, disabled integrations, and unsupported operations with stable codes and actionable next steps.

Proposed command UX, to agree with 00 before documenting as shipped:

```text
python examples/clients/gateway_client.py capabilities --gateway <origin>
python examples/clients/gateway_client.py submit --request <file> --key <stable-key>
python examples/clients/gateway_client.py status --intent <id>
```

Use environment variables or a supported local credential mechanism; never put bearer secrets into shell arguments or committed examples. Reject forwarding an existing token when redirects change origin.

## Deliverable 2 — Explicit website/gateway association

Consume 11's verified website connection record and 00's capability publication contract. Document how an agent is given the correct gateway URL and tenant context: operator setup, explicit integration configuration, or reviewed published metadata. The first release may require manual configuration.

A website inspection report can identify a candidate platform/API; it cannot authorize customer actions, install a client, or prove that a third-party endpoint belongs to the merchant. Validate selected gateway identity and delegated audience. Do not scrape hidden endpoints and silently execute them.

Provide a developer test recipe: connect fixture website, authenticate agent customer A, discover published website-backed capabilities, track order A, request a return, have an independently authenticated operator approve it, and fetch its verified receipt. Bot 12's lab provides the merchant-side test view; this client is the external view of the same operation.

## Deliverable 3 — Inbound agent-protocol company gateway (MCP or A2A; protocol not yet chosen)

Implement the inbound MCP server now, pinning supported SDK/specification versions from current official documentation. Use an independent reference MCP client in automated tests; a future commercial client choice must not block the core implementation.

Expose a small reviewed set of business tools for discovery, submission, and status using the same service authorization and execution methods. Implement the selected transport's authentication/resource-server requirements, audience validation, session behavior, and no token passthrough. Tool descriptions and upstream content remain untrusted to any model.

Propose explicit company tools such as `company.capabilities`, `company.request`, and `company.request_status`; finalize names/schemas with 00/14 before publication. Include capability-selected intent input, stable client request key, constraints, structured required-input/approval/uncertainty output, and receipt references. Bot 14 owns the company-agent runtime and its bounded typed plans behind these tools; bot 13 owns trusted business-knowledge retrieval. This bot owns protocol/server/client correctness and must pass the authenticated context to those services. The connection lab and connector administration remain operator-only; do not expose their credential/probe/write-test controls as customer-agent tools.

The inbound agent protocol (MCP or A2A; not yet chosen) is the external-agent-to-company interface. An off-by-default MCP adapter may land before the choice is made. Downstream MCP is a company connector to an existing business system and belongs to 01/05. They have separate credentials, permissions, schemas, trust boundaries, and lifecycle records. Connecting an upstream/downstream tool server must not publish its tools automatically to outside agents.

A2A remains a separate later interoperability choice; do not add it speculatively. Supported cancellation stops only eligible future work and never claims to reverse an existing provider mutation.

Do not expose operator approval, arbitrary connector credentials, generic `call_api`, or unreviewed upstream tools to the customer agent. Never route protocol calls directly to provider adapters in a way that bypasses the gateway's policy/ledger/verifier.

## Test matrix

| Scenario | Required result |
| --- | --- |
| No website integration | Discoverable unavailable capability/setup explanation; no fabricated result |
| Connected fixture/read | Actual provider data with source and freshness |
| Agent customer A requests customer B | Non-disclosing denial, no private cache/result |
| Return awaits approval | Same intent remains waiting; no agent self-approval path |
| Repeated submission | Stable key returns same intent, one operation/effect |
| Response lost after acceptance | Client recovers existing intent; no replacement write |
| Changed payload with same key | Conflict rather than silent mutation |
| Provider result unresolved | Client preserves uncertainty; operator can reconcile independently |
| Expired/revoked delegation | No new execution or protected-result disclosure |
| Protocol malformed/duplicate requests | Version-correct error handling without bypass |
| Tool/schema injection text | Cannot change identity, destination, constraint, or permitted action |
| Account/tenant changed | Old connection/token cannot silently gain new store access |

Run client tests across actual HTTP processes against 01's independent fake provider. For MCP, include actual independent client interoperability plus conformance tests matching the pinned version. The client must list tools, call discovery, submit a website-backed request, handle required input/approval waiting, and retrieve a verified receipt using MCP alone. Separate mocked SDK tests from real client evidence.

## Milestones and definition of done

1. Deliver HTTP client, request examples, stable retry/polling tests, and local fixture walkthrough now.
2. Validate the complete website-backed sandbox journey after 02/05 are configured, with agent/operator credentials kept separate.
3. Deliver the inbound MCP server and independent MCP client walkthrough against bot 14's company-agent runtime. Exercise all six platform pillars through the agreed service interfaces where applicable: intent interpretation, approved knowledge lookup, trust/execution, observable traces, authorized cache/routing, and versioned optimization provenance. Do not recreate those services inside the transport.
4. Publish a quickstart, supported versions/status mapping, troubleshooting table, and receipt/uncertainty semantics.

Completion evidence includes reproducible commands, test output, one intent/operation/provider-reference chain with sensitive values redacted, and a list of unsupported transport features. Do not claim named assistants automatically discover or install the gateway.
