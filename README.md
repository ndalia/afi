# Agent Gateway

A runnable starter for an agent-facing business interface: discover supported outcomes, submit a structured intent, enforce customer and business constraints, approve sensitive actions, and return evidence of the result.

**New to AFI?** [Two-minute onboarding: public website → knowledge → MCP → company agent](docs/getting-started.md).

**Start here:** [Product requirements](docs/prd.md), [Architecture](docs/architecture.md), [Roadmap](docs/roadmap.md), and [Next implementation brief](docs/next-build-prompt.md).

**Parallel development:** [Devin bot assignments and launch order](docs/devin/README.md).

**Expanded product target:** [Company agent behind an inbound agent protocol](docs/company-agent-platform.md) and [website integrations and connection lab](docs/website-integrations.md). These specify the next implementation; the current local demo described below does not yet provide these features. A local company-agent runtime (`/v1/agent/requests`, deterministic `CompanyAgentPlanner` by default, no model) is merged and described in [docs/company-agent-runtime.md](docs/company-agent-runtime.md).

This repository implements a **local commerce demo**. All identities, products, orders, and connector side effects are fixtures. No real return, refund, shipment, charge, or external message is created. Production mode deliberately refuses to start. The core is deterministic and does not require a model key.

## Run locally

Use Python 3.11 or later. The implementation was verified with Python 3.14.6; see [verification evidence](docs/verification.md).

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python -m uvicorn gateway.app:app --host 127.0.0.1 --port 8000 --reload
```

Open **http://127.0.0.1:8000** for the operator console and **http://127.0.0.1:8000/docs** for interactive OpenAPI documentation. On Windows, activate the environment with `.venv\Scripts\activate` before running the Python commands.

The console is served by the API. There is no separate frontend build, database service, Redis instance, cloud account, or LLM configuration to set up. SQLite is created at `./data/gateway.db` on first launch. Demo fixtures are seeded once with dates relative to the first launch, so a database kept for weeks will naturally age.

An optional Docker Compose configuration is included:

```bash
docker compose up --build
```

The Compose port is bound to localhost. The image and volume configuration are supplied as a convenience; the tested path is the Python command above.

## What you can try

| Scenario | Request | Expected behavior |
| --- | --- | --- |
| Product search | `products.search`, `{"query":"serum"}` | Filtered fictional catalog and a timestamped read receipt |
| Order tracking | `orders.track`, `{"order_id":"ord_1001"}` | Authorized order result; a subsequent equivalent read can use the cache |
| Eligible return | `returns.create`, `{"order_id":"ord_1001","reason":"Wrong item"}` | Plan awaiting approval, then a verified mock return |
| Missing information | `returns.create`, `{}` | `needs_input` and named missing fields |
| Outside return window | `returns.create`, order `ord_1002` | Denied without a provider write |
| Another customer's order | `orders.track`, order `ord_1003` | Denied without disclosing order data |
| Provider response lost | `returns.create`, order `ord_1004` | Approval performs one mock write, returns `verification_pending`, then reconciliation verifies it |
| Repeated request | Same body and `Idempotency-Key` | Same intent and its current state |
| Conflicting reuse | Different body, same `Idempotency-Key` | HTTP 409 |
| Policy change before approval | Create a return, edit the policy, then approve | Existing plan is denied as stale; submit a new intent |

The fixture allows one return per order. For a completely fresh walkthrough, stop the server and start with a new demo database filename:

```bash
GATEWAY_DB_PATH=./data/fresh-demo.db python -m uvicorn gateway.app:app --host 127.0.0.1 --port 8000
```

The `note` field is inert context. It does not grant permission, change policy, invoke arbitrary tools, or alter the typed workflow.

## Test a public website in the console

Choose **Public website test** in the sidebar. Enter a public page URL and click **Run all tests**
to run inspection, ingestion (including automatic linked-page fallback for large homepages), temporary publication, citations, caching, failure checks and cleanup
together. Results show passed, failed and skipped checks. The temporary source is revoked afterward.
You can also use the manual steps: enter a public HTTPS URL, inspect it, ingest a
page preview, explicitly publish the reviewed content locally, then ask a question and repeat
it to see measured knowledge-cache hits. Citations include source URLs and freshness. Built-in
checks demonstrate blocked destinations and no matching evidence; ingestion failures stay visible.
For example, inspect `https://basecamp.com/` and ingest the smaller page
`https://basecamp.com/reliable`, then ask `automatic failover`.

The local sign-in screen has a **Use local demo credentials** button. This test performs public
reads only; it does not connect a private company account or enable real commerce actions.
See [the console walkthrough and limits](docs/website-inspection.md#console-public-website-test)
and [real-company verification results](docs/public-website-verification.md).

## Ask Stripe questions in the console

Open **Stripe agent chat** in the sidebar to ask questions without Terminal or API calls.
The optional screen shows the answer, source citations, actual MCP tool requests, retrieval-cache
hits/misses and timing. **Repeat question** exercises the same retrieval path; **Clear chat**
removes the tab's displayed conversation. Questions use the prepared published Stripe About page,
not private Stripe accounts or payment capabilities.

This local feature requires MCP and the existing Codex sign-in, plus explicit server opt-in:
`GATEWAY_MCP_ENABLED=true GATEWAY_CONSOLE_CHAT_ENABLED=true`. It remains off by default.
AFI retrieves through MCP; Codex writes an answer from the returned evidence with tools disabled.
Model responses use your signed-in service; AFI/MCP stay on loopback. See the
[onboarding guide](docs/getting-started.md) for setup and limits.

## Run the external agent example

With the server running in one terminal, run this in another:

```bash
python scripts/demo.py
```

The script discovers capabilities, searches products, tracks an order, demonstrates idempotency, approves a mock return using the separate operator role, and reconciles a lost provider response. The combined script is a demonstration harness: a real external agent must never receive operator credentials. The script only sends the published demo credentials to localhost.

You can also use cURL:

```bash
curl http://127.0.0.1:8000/v1/capabilities \
  -H 'Authorization: Bearer demo-agent-key'

curl http://127.0.0.1:8000/v1/intents \
  -H 'Authorization: Bearer demo-agent-key' \
  -H 'Idempotency-Key: return-example-001' \
  -H 'Content-Type: application/json' \
  --data @examples/return-request.json
```

Approve the returned plan in the console. For a retry, reuse the original key and payload. For an intentional new request or a corrected `needs_input` request, use a new key. Do not generate a new key merely because the previous request timed out.

## Included implementation

- Capability catalog with JSON input schemas and approval metadata.
- Strict request validation and a bounded request body.
- Server-mapped demo principals with separate agent and operator roles.
- Tenant, customer, and capability checks before data access or cache lookup.
- Versioned business policy for return window, fees, and approval requirement.
- Persistent intent records, event timelines, plans, approvals, operation records, and receipts.
- Idempotency keys scoped to the tenant and agent principal, with request fingerprints and conflict detection.
- Expiring approvals bound to the stored plan, customer, constraints, and policy version.
- Authoritative mock readback before mutation success is reported.
- An explicit `verification_pending` state for ambiguous outcomes; reconciliation never blindly retries a write.
- Exact read caching with a freshness timestamp, short TTL, and tenant/customer/policy isolation.
- Local rate limiting per tenant and principal with `Retry-After` responses.
- A same-origin console with a request playground, journeys, approval actions, policy editing, event traces, and metrics from the database.
- Tests for the authorization and execution invariants that matter for this slice.

## HTTP contract

| Method | Path | Role | Purpose |
| --- | --- | --- | --- |
| GET | `/healthz` | Public local health | Process health and demo mode |
| GET | `/v1/capabilities` | Authenticated | Discover business outcomes and input schemas |
| POST | `/v1/intents` | Agent | Submit a typed request; requires `Idempotency-Key` |
| GET | `/v1/intents/{id}` | Owning agent or operator with `viewer` | Read current status, result, receipt, and events |
| GET | `/v1/intents` | Operator with `viewer` | Read the latest 200 intents |
| POST | `/v1/intents/{id}/approval` | Operator with `reviewer` | Approve or deny the referenced plan hash |
| POST | `/v1/intents/{id}/reconcile` | Operator with `reviewer` | Read back an ambiguous provider outcome |
| GET | `/v1/policies` | Operator with `viewer` | Read active business policy |
| PATCH | `/v1/policies` | Operator with `policy_editor` | Update with optimistic version checking |
| GET | `/v1/controls/writes` | Operator with `viewer` | Read the global and tenant write kill switches |
| PUT | `/v1/controls/writes` | Operator with `policy_editor` | Switch the tenant's external writes off or on |
| GET | `/v1/metrics` | Operator with `viewer` | Read persisted intent/cache/write counts |
| GET | `/v1/analytics?days=30` | Operator with `viewer` | Per-company report from the ledger: outcome rates and reasons, per capability and agent, approval wait, time to outcome, cache, provider failures, unresolved writes; traffic labelled `fixture`, `sandbox` or `live` |
| POST | `/v1/integrations/mapping-proposals` | Operator with `viewer` | Draft a read-only `mapped_http` connector from a catalog sample or an OpenAPI document, with a preview; nothing is bound |
| GET | `/v1/workspace` | Operator with `viewer` | Read the company profile without settings or credential references |
| GET | `/v1/session` | Operator | Read the operator's tenant, id, permissions and session expiry |

An operator missing the required permission gets 403 `{"detail": {"code": "permission_required", "permission": "<name>"}}`.

The generated contract is in [docs/openapi.json](docs/openapi.json). Refresh it with `python scripts/export_openapi.py`.

Errors carry a stable `code`. When the company's own system refuses the connector, the code says why: `authorization_required`, `reauthorization_required`, `insufficient_scope` or `provider_throttled` (see [connector access errors](docs/commerce-connectors.md#connector-access-errors)); other connector failures stay `connector_unavailable`, and other provider rejections `provider_conflict`.

The application statuses are `needs_input`, `pending_approval`, `succeeded`, `denied`, `failed`, and `verification_pending`. Read receipts distinguish `authoritative_read` and `cached_read`; successful mutations use `verified`. An optional, off-by-default [MCP interface](docs/agent-integration.md) exposes the same typed service; A2A is not implemented.

## Connect an external MCP agent

```bash
python -m pip install -e '.[mcp]'
GATEWAY_MCP_ENABLED=true python -m uvicorn gateway.app:app --host 127.0.0.1 --port 8000
```

Connect an MCP client to `http://127.0.0.1:8000/mcp/` using a local customer-agent bearer key. The three tools discover company capabilities, submit an idempotent typed request, and retrieve its current result/receipt. Operator powers stay in the separately authenticated console/HTTP routes.

In another terminal, run the independent SDK client:

```bash
AFI_AGENT_TOKEN=demo-agent-key python examples/clients/mcp_client.py --scenario track --key first-mcp-request
```

See [setup, schemas, retries, and current limits](docs/agent-integration.md). This implements the transport over the deterministic service; model-assisted planning and production OAuth remain separate work. MCP is disabled by default, uses the existing local demo identities, and retains the SDK's localhost Host/Origin protection.

## Local identities

| Demo bearer key | Tenant | Identity | Permission |
| --- | --- | --- | --- |
| `demo-agent-key` | `maison_demo` | `cus_alice` through `agent_alice` | The three capabilities for Alice's resources |
| `demo-operator-key` | `maison_demo` | Business operator | Every operator permission: review, approve, reconcile, and change demo policy |
| `demo-viewer-key` | `maison_demo` | Business operator | `viewer` only: read intents, metrics, policies and workspace |
| `demo-reviewer-key` | `maison_demo` | Business operator | `viewer` and `reviewer`: also approve, deny and reconcile |
| `demo-other-agent-key` | `other_demo` | `cus_bob` through `agent_bob` | A separate tenant used to test isolation |

These deliberately public keys are fixtures, not deployable authentication. The console contains both local roles so one person can demonstrate the flow. Run it on localhost with fictional data only. The API derives tenant and customer identity from the server mapping; request JSON cannot assert or replace them.

## Configuration

The application reads process environment variables; `.env` is not loaded automatically. [`.env.example`](.env.example) lists every variable with its default. To override settings, copy it, edit `.env`, and export it into the shell that starts the server:

```bash
cp .env.example .env
set -a; . ./.env; set +a
```

| Variable | Default | Meaning |
| --- | --- | --- |
| `GATEWAY_DEMO` | `true` | Local demo only; setting another value fails startup |
| `GATEWAY_MCP_ENABLED` | `false` | Serve the optional MCP endpoint; requires the `mcp` extra |
| `GATEWAY_DB_PATH` | `./data/gateway.db` | SQLite file for gateway and mock commerce state |
| `GATEWAY_LIMIT_PRINCIPAL_PER_MINUTE` | `120` | Requests per authenticated principal, in this process (`GATEWAY_RATE_LIMIT_PER_MINUTE` is still read as a fallback) |
| `GATEWAY_LIMIT_TENANT_PER_MINUTE` | `600` | Requests per tenant across all its principals, in this process |
| `GATEWAY_LIMIT_MAX_INFLIGHT_WRITES` | `8` | Concurrent write requests per tenant before `429 write_concurrency_exceeded` |
| `GATEWAY_LOG_LEVEL` | `INFO` | Level for the JSON logs the served app writes to stderr |
| `GATEWAY_LOG_ACCESS` | `true` | One redacted access line per request (request id, route template, status, tenant, principal; never headers, bodies or query strings) |
| `GATEWAY_CACHE_TTL_SECONDS` | `30` | Maximum exact-read cache TTL |
| `GATEWAY_APPROVAL_TTL_SECONDS` | `900` | Approval lifetime; `0` is useful for expiry tests |
| `GATEWAY_DATABASE_URL` | unset | PostgreSQL URL for the application role (needs the `postgres` extra). Set, the engine keeps intents, events, policy, cache, operations, connection records, company-agent requests and intake decisions in the ledger and only the outbox worker dispatches writes; the demo connectors still use the SQLite fixture at `GATEWAY_DB_PATH` |
| `GATEWAY_MIGRATION_DATABASE_URL` | unset | Owner-role URL; with `GATEWAY_DATABASE_URL`, startup provisions the profiles' tenants and pinned versions. Unset, startup fails if they are missing. Demo grants are seeded for mock companies only; a sandbox company gets them from `scripts/provision_demo_grants.py` (see `gateway/persistence/migrations/README.md`) |
| `GATEWAY_LIMIT_PROVIDER_WRITES_PER_MINUTE` | `60` | Writes the outbox worker sends per tenant through one pinned connector, in this process (PostgreSQL mode); over budget the row is held in `prepared` with `provider_budget_exhausted`; `0` disables |
| `GATEWAY_WORKER_POLL_SECONDS` | `0.5` | Idle poll interval of the in-process outbox worker (PostgreSQL mode); `0` disables it |
| `GATEWAY_WRITES_ENABLED` | `true` | Global write kill switch: `false` stops every tenant's external writes; any other value fails startup |
| `GATEWAY_COMPANY_CONFIG` | unset | A company profile JSON file or a directory of them. Unset uses the built-in mock profiles for `maison_demo` and `other_demo` |

### Company profiles

Each company gets one profile, a JSON file whose fields are defined in `gateway/company.py`. It sets the tenant, the environment (`mock`, `sandbox` or `live`), the enabled capabilities, and the connectors that reach the company's own systems (an existing API, a Zapier or Pipedream hook, a commerce platform). It also binds the `read`, `write` and `verify` roles to those connectors. `companies/example-http.json` reads and verifies against a company API and writes through a webhook.

Profiles hold only `credential_ref` names, never secret values. `GET /v1/workspace` shows operators the profile without settings, URLs or credential references.

Three connector kinds are implemented: `demo`, `http` (a company that serves the [gateway connector protocol](docs/commerce-connectors.md#http-connector-protocol-kind-http)) and `mapped_http` (a reviewed mapping of the company's own read endpoints; see [mapped connectors](docs/commerce-connectors.md#mapped-connectors-kind-mapped_http)). Startup refuses any profile that uses another kind instead of quietly falling back to mock commerce.

To serve a real store's catalog, draft a mapping, review it, and start the gateway with it. For example, the Dew Edit sandbox store on Ambassadors:

```bash
python scripts/propose_mapping.py https://ambassadors-mvp.vercel.app/api/v1/catalog --provider "Dew Edit on Ambassadors" > dew-edit.json
GATEWAY_COMPANY_CONFIG=examples/companies/dew-edit.json python -m uvicorn gateway.app:app --host 127.0.0.1 --port 8000
```

`examples/companies/dew-edit.json` is the reviewed result: `products.search` for `demo-agent-key` reads the live Dew Edit catalog. Its other capabilities are off until Ambassadors issues AFI a read credential for orders.

## Tests

```bash
python -m unittest discover -s tests -v
```

Tests use isolated temporary SQLite databases and FastAPI's test client. They never call third-party services. See [verification notes](docs/verification.md) for the checks actually run on this starter.

## Repository map

| Path | Responsibility |
| --- | --- |
| `gateway/app.py` | HTTP routes, authentication dependencies, payload limits, static console |
| `gateway/models.py` | Strict capability, request, and response schemas |
| `gateway/auth.py` | Local principal mapping and rate limiter |
| `gateway/engine.py` | Intent state transitions, policies, approval binding, cache and verification |
| `gateway/commerce/` | Typed connector contract and the per-tenant connectors each capability reads, writes and verifies through |
| `gateway/connectors.py` | Legacy aliases of the contract's outcome classes |
| `gateway/db.py` | SQLite schema, transactional persistence, and fictional fixtures |
| `gateway/static/` | Console HTML, CSS, and JavaScript |
| `tests/` | Behavioral and safety regression tests |
| `examples/` | Copyable structured intent requests |
| `scripts/demo.py` | Local external-agent and operator demonstration |
| `docs/` | PRD, architecture, implementation roadmap, OpenAPI, and next build brief |

## Production path

The next milestone is a controlled pilot with one merchant, one agent client, and one live connector. Add real customer delegation and operator authentication, separate the authoritative merchant system from gateway state, move persistence to Postgres with migrations and tenant isolation controls, and run external operations through durable workers with explicit reconciliation.

The current mock keeps gateway records and commerce fixtures in the same SQLite database. It demonstrates control flow, not cross-system transactions or production recovery guarantees. Reads and eligibility checks still use the local store; adding a real connector requires adapting those paths as well as the mutation interface. Rate limiting is process-local, events are not tamper-evident, and no background recovery worker is present. An accepted operation interrupted before execution remains pending for review; reconciliation does not automatically resubmit it.

The optional MCP adapter calls the same governed service; A2A remains future work. OAuth/delegation, production keys and secret management, signed webhooks, automated telemetry export, richer data retention controls, a model-assisted planner, and an eval-gated optimization loop remain release work. Creating a return does not issue a refund or buy a shipping label.

See [docs/next-build-prompt.md](docs/next-build-prompt.md) for the next concrete implementation brief and acceptance gates.
