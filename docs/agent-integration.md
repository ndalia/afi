# Connect an external agent to AFI

AFI now provides an optional inbound MCP company gateway alongside the HTTP API. The first implementation exposes the existing typed capability service through the official Python MCP SDK 2.3.0 over Streamable HTTP. It uses the same request validation, authentication, policy, idempotency ledger, event traces, and verifier as REST through an in-process ASGI bridge.

This is a working local transport for the demo service. Authentication still uses the fixed server-mapped demo agent keys; non-demo mode still refuses to start. The transport does not implement production OAuth/delegated consent, a model-driven company agent, live website integrations, or downstream MCP tool connectivity. Enabling MCP does not change those limits.

## Standalone HTTP client

[`examples/clients/gateway_client.py`](../examples/clients/gateway_client.py) is an external customer agent for the published HTTP API (`GET /healthz`, `GET /v1/capabilities`, `POST /v1/intents`, `GET /v1/intents/{id}`). It uses only the Python standard library, needs no extra, and is separate from `scripts/demo.py`: it holds one customer-agent credential and never calls approval, reconciliation, policy, connection or website routes.

```bash
python -m uvicorn gateway.app:app --host 127.0.0.1 --port 8000      # terminal 1: default demo, no /mcp
export AFI_GATEWAY_URL=http://127.0.0.1:8000                         # terminal 2
export AFI_AGENT_TOKEN=demo-agent-key   # local fixture key; or AFI_AGENT_TOKEN_FILE=<chmod 600 file>
python examples/clients/gateway_client.py capabilities
python examples/clients/gateway_client.py submit --request examples/track-request.json --key track-001
python examples/clients/gateway_client.py submit --request examples/return-request.json --key return-001 --wait
python examples/clients/gateway_client.py status --intent <intent-id> --wait
```

While the last two wait, an operator approves in the workspace or with `scripts/demo.py`'s operator role; the client cannot approve. Add `--json` for machine-readable output. Behaviour:

- **Gateway and identity.** Only an explicit origin (`--gateway` or `AFI_GATEWAY_URL`): `https`, or `http` on loopback, with no path, query or userinfo. `capabilities` prints the origin, the environment (`/healthz` mode), the business, and each capability's version, fields, read/write and approval requirement. A public website is never assumed to host a gateway.
- **Credentials.** From `AFI_AGENT_TOKEN` or a private `AFI_AGENT_TOKEN_FILE`, never from an argument. The value is redacted from all output and never written to disk. Redirects are refused, so a token is never forwarded to another location, and environment proxies are ignored.
- **Typed requests only.** A request file is `{capability, input, constraints, note}` for `products.search`, `orders.track` or `returns.create`, checked against the published input schema before sending. Unknown capabilities, fields, URLs or paths are rejected locally and nothing is sent. Unpublished capabilities show as setup state.
- **Idempotency.** The ledger (`AFI_CLIENT_STATE`, default `~/.afi-client/requests.json`, mode 0600, no secrets) records each key, a SHA-256 payload fingerprint and the returned intent id *before* the request is sent. Retries after an uncertain transport failure reuse the same key and payload. A changed payload under a recorded key is refused (`local_key_conflict`), as the gateway does (`idempotency_conflict`).
- **Clarification.** `needs_input` lists the missing fields. `revise --from-key <old> --key <new> --set field=value` (or `--interactive`) submits the corrected request as a new logical request with a new key, linked by `revision_of`. Nothing is guessed.
- **Approval and uncertainty.** `pending_approval` and `verification_pending` are polled on the same intent with bounded exponential back-off (`--wait-timeout`, `--interval`, `--max-interval`), honouring `Retry-After`. `verification_pending` is reported as uncertain. A new key for the same order while a write is unresolved is refused (`unresolved_request_exists`): a lost response never produces a replacement write.
- **Receipts.** Reads say whether they were fresh (`authoritative_read`) or reused (`cached_read`) and how long they may be reused. A verified return receipt names the provider record and states that a return record is not a refund, shipment or settlement.
- **Errors.** Stable gateway codes (`unauthorized`, `agent_required`, `scope_required`, `capability_not_enabled`, `rate_limited`, `writes_disabled`, `provider_throttled`, `insufficient_scope`, `authorization_required`, `resource_not_accessible` and others) are shown with a next step and mapped to exit codes: 0 done, 10 needs input, 11 still waiting, 12 denied, 13 setup or business action needed, 14 credential, 15 rate limited, 16 key conflict, 17 uncertain transport, 18 invalid request.

### Company agent requests (`company-agent/v1`)

The same client speaks the company-agent contract (`docs/company-agent-runtime.md`), which the default gateway serves: `POST /v1/agent/requests`, `GET /v1/agent/requests/{id}`, `POST …/continuations` and `POST …/cancel`.

```bash
python examples/clients/gateway_client.py agent-submit --request outcome.json --key agent-001 --wait
python examples/clients/gateway_client.py agent-continue --request-id <agr_…> --key agent-001-c1 --set reason="Too small" --wait
python examples/clients/gateway_client.py agent-status --request-id <agr_…> --wait
python examples/clients/gateway_client.py agent-cancel --request-id <agr_…>
```

`outcome.json` is an `AgentRequest`: `{"outcome": {"kind": "structured", "capability": "returns.create", "input": {"order_id": "ord_1001"}}, "constraints": {"max_fee_cents": 0}}`, or `{"kind": "natural_language", "text": "…"}`. Tenant, customer, grant and approval fields are refused locally and by the service (422).

- `needs_input` prints each missing field's prompt. `agent-continue` sends the clarification's `revision` with the answers, under its own key.
- `awaiting_approval`, `queued`, `running` and `verification_pending` are polled on the same request. `verification_pending` effects are reported as `unknown`, and nothing is resubmitted.
- Completed requests show the `company-agent-receipt/v1` statement and each effect's `verified` state.

The default gateway serves these routes from the company-agent runtime (`gateway/agent/service.py:CompanyAgent`). Its planner is the deterministic `CompanyAgentPlanner` (`gateway/intake/company_agent.py`, no model; `GATEWAY_PLANNER=deterministic` is the default, see `docs/intake-evaluation.md`). One transport test class still uses the fixture `tests/transports/agent_fixture.py`, which maps one structured outcome to one engine intent through the gateway's own `/v1/intents` and refuses natural-language outcomes. It adds nothing when the gateway already serves the real `/v1/agent` routes.

Cross-process coverage is in `tests/transports/test_http_client.py`: client process → gateway process → storefront fixture API process, with effects counted at the provider.

## Start the gateway

Use the repository virtual environment and install the optional dependency:

```bash
python -m pip install -e '.[mcp]'
GATEWAY_MCP_ENABLED=true python -m uvicorn gateway.app:app --host 127.0.0.1 --port 8000
```

The endpoint is `http://127.0.0.1:8000/mcp/`, including the trailing slash. MCP is disabled by default. If port 8000 is occupied, select another loopback port in the server command and pass the corresponding URL to the client.

Every MCP protocol request requires the customer agent's `Authorization: Bearer …` header. Operator credentials cannot access this transport, and the tool catalog does not contain approval, policy-editing, connection-administration, or reconciliation tools. An agent cannot grant itself operator authority.

## Tools

| Tool | Arguments | Result |
| --- | --- | --- |
| `afi_search_knowledge` | `{"request":{"query":"shipping","source_id":"ks_..."}}` (`source_id` optional) | Published customer-facing knowledge passages, citations and freshness; no URL fetching or writes |
| `afi_capabilities` | `{}` | Permitted business identity, capabilities, input schemas, versions, and approval metadata |
| `afi_request` | `{"request": <IntentRequest>, "idempotency_key": "<stable-key>"}` | Current intent state, result/error, events, plan/approval metadata, and receipt |
| `afi_request_status` | `{"intent_id": "<existing-intent-id>"}` | The caller's current authorized intent state; never retries a provider write |
| `afi_agent_request` | `{"request": <AgentRequest>, "request_key": "<stable-key>"}` | `AgentRequestView` (company-agent/v1) from `POST /v1/agent/requests` |
| `afi_agent_status` | `{"request_id": "<agr_…>"}` | `AgentRequestView` from `GET /v1/agent/requests/{id}` |
| `afi_agent_continue` | `{"request_id": "<agr_…>", "continuation": {"revision": n, "answers": {…}}, "continuation_key": "<key>"}` | New revision after a `needs_input` clarification |
| `afi_agent_cancel` | `{"request_id": "<agr_…>", "revision": n}` | Stops future steps; committed effects stay and are reported |

Read `structured_content` from successful tool results. Check the SDK's `is_error` flag before treating a result as an intent. Protocol/validation/authorization failures are tool or transport errors; business denials and waiting states remain inspectable intent results.

The request uses the same envelope as `POST /v1/intents`:

```json
{
  "request": {
    "capability": "orders.track",
    "input": {"order_id": "ord_1001"},
    "constraints": {"max_fee_cents": 0}
  },
  "idempotency_key": "mcp-track-example-001"
}
```

The `afi_agent_*` tools are the company-agent contract (`docs/company-agent-runtime.md`). They call the same fixed `/v1/agent/requests` paths as HTTP clients, through the in-process bridge with the caller's credential. They never call the engine, a connector or a provider directly.

- Their input schemas are the contract's request models: imported from `gateway.agent.contract` by `gateway/transports/agent_contract.py`. That module still keeps a field-for-field mirror as an import fallback; with the runtime merged the import succeeds and the mirror is not used. They have no tenant, customer, grant, approval or URL fields, and unknown fields are rejected.
- Approval stays on the operator route `POST /v1/intents/{intent_id}/approval` against the plan step's `intent_id`.
- The default gateway serves the real `/v1/agent` routes, so with MCP enabled these tools reach the company-agent runtime. `tests/transports/test_mcp_agent_http.py` runs them against it, across processes, and counts effects at the provider.

An external agent supplies neither tenant/customer identity nor operator approval. The gateway derives authority from authenticated server-side context and rechecks private-resource ownership. Do not forward the incoming bearer token to a commerce provider.

## Run the independent MCP client

The supplied client uses the official SDK's `Client` with `streamable_http_client` and a configured `httpx2.AsyncClient` for bearer headers. It does not import gateway internals or possess operator credentials. It lists the actual tools, calls capability discovery, submits a read, retrieves the same intent by ID, and prints complete structured results.

```bash
export AFI_AGENT_TOKEN=demo-agent-key
python examples/clients/mcp_client.py --scenario search --query serum --key mcp-search-example-001
python examples/clients/mcp_client.py --scenario track --order ord_1001 --key mcp-track-example-001
```

Repeat the exact command with the same key to recover the same logical request. Change the key for an intentional new request. Keep the original key and payload after an uncertain transport failure; do not assume that a failed connection means the server did not accept the request.

Retrieve a previously printed intent ID without submitting more work:

```bash
python examples/clients/mcp_client.py --intent int_REPLACE_WITH_RETURNED_ID
```

For another local port, add `--url http://127.0.0.1:8017/mcp/`. This example deliberately accepts only explicit localhost HTTP endpoints and reads its bearer token from `AFI_AGENT_TOKEN`, never from a command-line secret argument. It disables environment proxy use; the SDK prevents credential forwarding through cross-origin redirects. Do not use the published demo keys for a hosted deployment.

## Submit a return through another MCP client

After listing tools and reading capability schemas, call `afi_request` with:

```json
{
  "request": {
    "capability": "returns.create",
    "input": {"order_id": "ord_1001", "reason": "Wrong item received"},
    "constraints": {"max_fee_cents": 0}
  },
  "idempotency_key": "mcp-return-example-001"
}
```

On a fresh demo database this produces `pending_approval`, with no provider write yet. An independently authenticated operator reviews the exact plan in the console. The agent then calls `afi_request_status` for the same intent; it cannot approve its own request. Existing fixture returns can cause a policy denial instead. The `ord_1004` fixture demonstrates a committed write followed by a lost response, requiring operator reconciliation.

## State handling

- `needs_input`: show named missing fields; submit corrected input as a new logical request/key.
- `pending_approval`: keep the intent ID and poll with backoff; do not resubmit a replacement write.
- `verification_pending`: the write outcome is uncertain. Poll the original intent while the operator investigates/reconciles; do not invoke another create.
- `succeeded`: inspect the receipt. Read receipts distinguish freshness/cache semantics; a verified return means the return record exists, not that a refund or shipment occurred.
- `denied` or `failed`: present the stable reason and permitted next step; never reinterpret a denial as permission to use another connector.

Separate rate-limit windows bound authenticated protocol traffic and application requests. Each tool operation consumes the shared REST/application allowance once; protocol discovery and metadata do not consume that allowance. Follow any `Retry-After` guidance rather than polling continuously. A lost response, protocol acknowledgement, or model claim is not proof of a completed business action.

## Verification and next business-ready gates

Run the transport tests supplied with this implementation and the existing invariant suite using `python -m unittest discover -s tests -v`. The independent client above is the socket-based interoperability check; report its actual results separately from in-process tests.

Before selling a hosted connection, implement and verify production identity/delegation and operator login, secure per-tenant connector credentials, one actual website/provider integration with authoritative readback, durable dispatch/reconciliation, tenant-isolated production persistence, shared limits, and deployment/restore/runbook evidence. The planned company-agent reasoning, knowledge, routing/cache, and optimization work must continue to use this same authorized execution service. See [the company-agent platform specification](company-agent-platform.md), [website integrations](website-integrations.md), and [bot assignments](devin/README.md).

The automated interoperability suite is `python -m unittest discover -s tests -p 'test_mcp*.py' -v` after installing the extra. It includes actual SDK protocol messages over ASGI and a separate gateway/provider socket test with a committed write followed by timeout. The standalone example client was also exercised against a running localhost gateway. See [verification evidence](verification.md). The ten fixture questions in `evals/mcp/read-only.xml` are a manual usability-evaluation set; no model accuracy is claimed.

SDK references: [Python SDK](https://github.com/modelcontextprotocol/python-sdk), [ASGI lifecycle/mounting](https://py.sdk.modelcontextprotocol.io/run/asgi/), [client transport](https://py.sdk.modelcontextprotocol.io/client/). Versions and concrete behavior are pinned/tested here; production OAuth compliance has not been established.
