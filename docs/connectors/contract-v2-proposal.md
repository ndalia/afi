# Connector contract: Shopify mapping to v1 and v2 proposal

**Proposal for Bot 01 and the integration lead to ratify. Nothing here is implemented.**
Contract v1 is Bot 01's typed commerce boundary, now on main in `gateway/commerce/contract.py`
and documented in [`docs/commerce-connectors.md`](../commerce-connectors.md). v1
stays as a whole-order USD contract. Neither the shared models (`gateway/models.py`,
`gateway/connectors.py`) nor the OpenAPI schema change until v2 is ratified.

## v1 on main (summary)

- `CommerceContext(tenant_id, customer_id)`
- `search_products`, `get_order`, `order_evidence`
- `create_return(ReturnRequest(order_id, reason, fee_cents, currency, operation_key))`
- `find_return(operation_key)`
- Errors: `KnownRejection`, `SafePreDispatchFailure`, `AmbiguousOutcome`, `InvalidEvidence`,
  `VerificationUnavailable`
- `Guarantees`: `idempotent_by_key`, `lookup_by_key`, `absence_authoritative_after_seconds`

## Shopify candidate against v1

| v1 element | Shopify `2026-10` | Fit |
| - | - | - |
| `search_products` | `products(first:, query:)` | fits |
| `get_order` / `order_evidence` | `order(id:)` with an ownership check on `customer.id` | fits once the customer mapping (D4) exists |
| `create_return` (whole order) | `returnCreate` needs explicit `fulfillmentLineItemId` and `quantity` | **gap**: the adapter would have to expand "whole order" into every returnable line item itself, which hides the actual item scope from the approval |
| `fee_cents` + `currency` | `returnShippingFee` / `restockingFee` in the shop's currency | **gap**: the currency is set by the shop, and v1 is USD-only |
| `find_return(operation_key)` | no lookup by key (no reference field on `Return`) | **unsupported** |
| `idempotent_by_key` | `false`, because `returnCreate` has no `@idempotent` | — |
| `lookup_by_key` | `false` | — |
| `absence_authoritative_after_seconds` | `null`: absence is never authoritative, since there is no key to look up | — |

**Consequence under v1:** after an `AmbiguousOutcome`, the engine cannot reconcile automatically.
With this descriptor it must keep the operation `unresolved` and route it to manual review.
That is the correct, safe behavior, and it is why automated Shopify writes stay disabled for now.

## v2 proposal

1. **Money.** Replace `fee_cents: int` with `Money(amount_minor: int, currency: str)`, where
   `currency` is an uppercase ISO 4217 code and `amount_minor` uses that currency's minor-unit
   exponent (for example JPY 0, USD 2, KWD 3). Plan approval binds both values. The provider must
   report the currency, and a mismatch fails closed. There is never implicit FX.
   `Constraints.max_fee_cents` becomes `max_fee: Money`.
2. **Line-item returns.**
   ```text
   ReturnRequest(
     order_id, operation_key, reason,
     lines: [ReturnLine(provider_line_ref, quantity)],   # quantity >= 1
     fees: [Fee(kind: "return_shipping"|"restocking", amount: Money)],
   )
   ```
   `order_evidence` gains
   `returnable_lines: [ReturnableLine(provider_line_ref, sku, returnable_quantity, already_returned_quantity, fulfillment_ref)]`.
   The approval binds the exact `lines`. Execution re-reads `returnable_lines`, and any
   `quantity > returnable_quantity` raises `KnownRejection(eligibility_changed)`.
3. **Reconciliation without key lookup.** Add the descriptor value
   `reconcile_by = "key" | "order_diff" | "none"`, along with
   `list_returns_for_order(order_id) -> [ReturnEvidence]`. Under `order_diff`, the engine snapshots
   the order's returns before dispatch (persisted with the operation intent) and holds a per-order
   lock, and verification accepts exactly one new return matching the bound lines. `none` means an
   ambiguous outcome is always manual.
4. **Return evidence.** `ReturnEvidence(provider_return_ref, order_id, customer_id, status, lines, fees, created_at)`
   uses a normalized `status` of `requested | open | closed | declined | canceled`, and is
   verified field by field against the plan (see the readback section of the Shopify research note).

Migration: v1 adapters (including `DemoCommerce`) adapt by mapping whole-order to a single
synthetic line and USD to `Money(…, "USD")`. Public request and response models and OpenAPI
change only at ratification, coordinated by the integration lead.

## Adapter registration

The adapter registers as a `ConnectorConfig` with `kind="shopify"` in the per-company profile
(`gateway/company.py`). Its `settings` (str/int/bool only, with no secret-looking keys) are
`shop_domain`, `api_version` (pinned), `write_enabled` (`false`), and `reconcile_by`
(`"order_diff"` or `"none"`). The Shopify credential is named only by the separate
`credential_ref` field, and the profile never holds a secret value. If that reference is unset or
resolves to an empty value, `CompanyProfile.connector_status` reports the connector as
`missing_credentials`, and every capability bound to it stays unavailable (fail closed). Until a
`shopify` factory is registered, `kind="shopify"` is an unsupported kind: the gateway refuses to
start with a profile that names it and never falls back to demo commerce (fail closed).
