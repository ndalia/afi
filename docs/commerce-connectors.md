# Commerce connector contract (v1)

Implemented in `gateway/commerce/`. This is the boundary between the gateway's
authorization/execution service and a company's own systems. It is local
reference code: the connectors that exist today are the local mock fixture and
the generic `http` kind, and the fixed `allbirds_public` catalog reader. The latter
has been tested against the live public website but supplies no private account or
mutation authority; no live-provider write guarantee is established.

The `allbirds_public` kind is credential-free and restricted to `products.search`.
It does not accept custom URLs, credentials or write roles. `Product.inventory` is
nullable when the source does not publish a stock quantity; existing providers
continue to return a quantity when known. See the [public test guide](local-login-lab.md#test-a-real-public-company).

## Roles and per-tenant bindings

A capability needs one or more roles, each bound to a company connector:

| Capability | read | write | verify |
| --- | --- | --- | --- |
| `products.search` | yes | | |
| `orders.track` | yes | | |
| `returns.create` | ownership + eligibility evidence | create the return | authoritative lookup by operation key |

A company profile (schema owned by the integration lead in `gateway/company.py`)
lists its connectors and binds roles to them, with optional per-capability
overrides:

```json
{
  "tenant_id": "acme", "environment": "sandbox", "currency": "USD",
  "capabilities": ["orders.track", "returns.create"],
  "connectors": [
    {"id": "acme-erp", "kind": "http", "provider": "Acme ERP", "roles": ["read"],
     "settings": {"base_url": "https://erp.example"}, "credential_ref": "ACME_ERP_TOKEN"},
    {"id": "acme-oms", "kind": "http", "provider": "Acme OMS", "roles": ["write", "verify"],
     "settings": {"base_url": "https://oms.example"}, "credential_ref": "ACME_OMS_TOKEN"}
  ],
  "bindings": {"read": "acme-erp", "write": "acme-oms", "verify": "acme-oms"},
  "capability_bindings": {"orders.track": {"read": "acme-erp"}}
}
```

`ConnectorRegistry.from_profile(profile, factories)` builds a connector per
entry through the factory registered for its `kind` and refuses the profile
(`ConnectorConfigError`) when a role is unbound, a connector does not implement
or declare a bound role, a credential named by `credential_ref` is not set, a
`demo` connector is used outside `mock`, or the currency is not USD.
`credential_ref` names an environment variable or secret; profiles never hold
credential values.

## Calls

Every call takes a `CommerceContext(tenant_id, customer_id)` built from the
authenticated principal. Intent text never reaches a connector as authority.

- `search_products(ctx, ProductQuery) -> list[Product]`
- `get_order(ctx, order_id) -> Order | None` (None when the customer does not own it)
- `order_evidence(ctx, order_id) -> OrderEvidence | None`: status, delivery time and whether a return exists. The gateway applies its own policy to these facts.
- `create_return(ctx, ReturnRequest) -> ReturnRecord`
- `find_return(ctx, operation_key) -> ReturnRecord | None`

Connector output is parsed into strict records (`parse`) and unknown provider
fields are dropped. `owned` re-checks customer ownership and `verify_return`
accepts a return only if order, customer, operation key, fee, currency and
status all match the approved request.

## Outcomes

| Class | Meaning | Gateway action |
| --- | --- | --- |
| `KnownRejection` | Provider refused and committed nothing | Fail the intent with the provider's code |
| `SafePreDispatchFailure` | Request never reached the provider | May retry with the same operation key |
| `AmbiguousOutcome` | Provider may have committed (includes any timeout after sending) | Mark uncertain; reconcile by key before any further write |
| `InvalidEvidence` | Output malformed or outside the caller's tenant/customer | Never success; leave unresolved |
| `VerificationUnavailable` | Lookup could not run | Leave unresolved; distinct from "not found" |

`AmbiguousWrite` and `BusinessConflict` in `gateway/connectors.py` remain as
aliases of `AmbiguousOutcome` and `KnownRejection`; that module holds nothing else.

## Guarantees and pinning

Each connector declares `Guarantees(idempotent_by_key, lookup_by_key,
absence_authoritative_after_seconds)`. A write binding requires
`idempotent_by_key` and a verify binding requires `lookup_by_key`, otherwise the
profile is refused. `absence_authoritative_after_seconds=None` means a "not
found" never proves the write did not commit.

`TenantConnectors.pin(capability)` returns `{"write", "verify",
"contract_version"}` to store on the operation before dispatch;
`pinned_verifier(pin)` resolves only that connector (also checked against a fingerprint of its kind, provider, settings and credential_ref; role changes do not alter it) and raises
`ConnectorUnavailable` if it is gone, so a rebinding never switches provider
for an unresolved operation.

## Operation keys

The operation key is the gateway operation id (`op_<uuid>`), scoped to one
tenant and sent as the provider idempotency key. A provider must keep it at
least as long as the gateway may reconcile the operation; the required
retention window for real providers is an open decision.

## HTTP connector protocol (`kind: "http"`)

`HttpCommerceConnector` (`gateway/commerce/http_connector.py`) talks to any company system that serves these routes, for example an existing API or a Zapier/Pipedream flow that adapts its tools to them. Every call sends `Authorization: Bearer <credential_ref value>`. `base_url` must be `https`, except plain `http` on loopback for local tests. Redirects are not followed.

| Call | Route | Mapping |
| --- | --- | --- |
| `search_products` | `GET /v1/products?query=&max_price_cents=` | 200 JSON list |
| `get_order` | `GET /v1/customers/{customer_id}/orders/{order_id}` | 200 order, 404 means not visible |
| `order_evidence` | `GET .../orders/{order_id}/evidence` | 200 evidence, 404 means not visible |
| `create_return` | `POST /v1/returns`, `Idempotency-Key: <operation_key>` | 200/201 means the record is checked against the request; 4xx (except 408) is `KnownRejection` with the body's `code`; 408, 5xx and timeouts after connecting are `AmbiguousOutcome`; failing to connect is `SafePreDispatchFailure` |
| `find_return` | `GET /v1/returns/{operation_key}` | 200 record, 404 not found; anything else is `VerificationUnavailable` |

Records whose customer, order, or operation key differ from the request are `InvalidEvidence`. Guarantees come from the boolean settings `idempotent_writes` and `lookup_by_operation` and the integer `absence_authoritative_after_seconds`; they default to none, which makes the registry refuse write and verify bindings. They are claims the company makes about its endpoint, so the gateway cannot verify them. Say who confirmed them in the profile review.

## Fake provider

`gateway/commerce/fake_provider.py` is a test double that runs in its own process with its own SQLite file:

```bash
python -m gateway.commerce.fake_provider --port 8100 --db data/fake-provider.db \
  --tenant-token maison_demo=fake-maison-token --admin-token fake-admin-token
```

Inject one-shot faults with `POST /_admin/faults` (`{"operation": "create_return", "mode": "commit_then_timeout"}`, admin bearer token) and inspect everything it committed with `GET /_admin/returns`. Modes: `commit_then_timeout`, `timeout` (no commit), `conflict`, `malformed`, `foreign_record`, `unavailable`, `stale`. Duplicate requests under one key replay the original record; a changed payload under the same key returns 409 `idempotency_key_reused`.

`tests/fake_provider/` runs it as a subprocess and shows that a gateway rollback leaves the provider's commit in place, that reconciliation by operation key finds the original without a second create, and that a restart keeps committed effects. Its semantics are what that file implements. It is not evidence for any real provider: each pilot adapter has to prove its own idempotency and lookup behavior in a sandbox.

## How the engine uses it

`Engine` holds a `ConnectorRegistry` and never touches a provider directly:

- reads and ownership/eligibility evidence come from
  `registry.tenant(tenant_id).reader(capability)`, called outside the gateway
  transaction so no database lock is held across a provider call;
- `_prepare_operation` stores the worker's request shape on the operation,
  including `connector_pin` from `TenantConnectors.pin(capability)`;
- the write uses `pinned_writer(pin)` and reconciliation `pinned_verifier(pin)`,
  so a repointed or removed connector fails closed instead of resolving an
  operation it never performed;
- reconciliation passes the operation's own customer in `CommerceContext`, never
  the operator's empty one, and typed outcomes map to intent state:
  `KnownRejection` and `SafePreDispatchFailure` fail the operation (`failed`,
  `aborted`), everything else leaves it unresolved until an authoritative lookup.

A company whose write or verify connector is unbound (disabled, missing
credentials) is denied at planning with `connector_unavailable`; no other
company is affected.
