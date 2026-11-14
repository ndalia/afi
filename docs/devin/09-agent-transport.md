# Bot 09 — One demanded external-agent transport

This is a conditional assignment. Start implementation only after the pilot chooses an actual client and MCP or A2A. Follow `docs/devin/README.md`; depend on 00/02's service/auth contracts and 04's lifecycle semantics.

## Ownership

Own new `gateway/transports/`, `tests/transports/`, `examples/clients/`, and `docs/agent-integration.md`. Shared routes, models, dependencies, and schema changes require 00's coordination.

## Work

- Pin one protocol/SDK version using current official documentation. Implement only the selected transport; do not build both speculatively.
- Map discovery, structured submission, required input, approval wait, polling/updates, errors, receipts, and cancellation accurately. Call the same authorized application service as HTTP.
- For MCP, implement the selected transport and resource-server authorization/discovery requirements with audience validation and no token passthrough. For A2A, implement its Agent Card, task binding/lifecycle, authentication, and required conformance behavior.
- Maintain stable idempotency and operation identity across transport retries. Preserve customer scope/constraints and non-disclosing error semantics.
- Provide a minimal independent client example that never possesses operator credentials.

## Acceptance

An independent client discovers capabilities, obtains the selected delegation, submits an authorized read and return request, handles missing input/approval waits, and retrieves a verified receipt. Test unauthorized scopes, tenant confusion, duplicate delivery, malformed protocol requests, disconnection, and unresolved writes. Conformance checks must match the pinned version.

Deliver client instructions, protocol version/conformance evidence, and remaining interoperability limits. If no client/protocol is selected, deliver a short decision brief and stop before adding transport code.
