# Commerce connector contract (v1)

Implemented in `gateway/commerce/`. This is the boundary between the gateway's
authorization/execution service and a company's own systems. It is local
reference code: only the mock fixture connector exists today, and nothing here
proves the guarantees of a real provider.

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
aliases of `AmbiguousOutcome` and `KnownRejection`.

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
