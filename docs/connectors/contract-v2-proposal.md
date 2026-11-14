# Connector contract: Shopify mapping to v1 and v2 proposal

**Direction ratified by Bot 01 and the integration lead. Nothing here is implemented.**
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

**Consequence under v1:** a Shopify write cannot be configured at all. At startup,
`TenantConnectors._check_write_safety` raises `ConnectorConfigError` when a write binding lacks
`idempotent_by_key` or a verify binding lacks `lookup_by_key`. A v1 Shopify pilot profile is
therefore read-only: it leaves `returns.create` out of `capabilities` and binds no write or verify
role to the Shopify connector.

## v2 proposal

1. **Money.** Replace `fee_cents: int` with `Money(amount_minor: int, currency: str)`, where
   `currency` is an uppercase ISO 4217 code and `amount_minor` uses that currency's minor-unit
   exponent (for example JPY 0, USD 2, KWD 3). Plan approval binds both values. The provider must
   report the currency, and there is never implicit FX. Money covers every money field:
   `Product.price_cents`, `Order.total_cents`, `ReturnRecord.fee_cents`,
   `ProductQuery.max_price_cents` and `Constraints.max_fee_cents` (which becomes `max_fee: Money`),
   all in the currency of `CompanyProfile.currency`. A provider currency that differs from the
   profile currency, on a read or in write evidence, is `InvalidEvidence`.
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
   `OrderEvidence.return_exists` stays alongside `returnable_lines`.
3. **Reconciliation without key lookup.** Add `reconcile_by = "key" | "order_diff" | "none"` to
   `Guarantees`, declared by the adapter's code. A profile setting may only downgrade
   `order_diff` to `none`, never upgrade. Add
   `list_returns_for_order(ctx, order_id) -> [ReturnEvidence]`, which raises
   `VerificationUnavailable` when the context has no `customer_id`.
   - Write-safety rule: a write binding is allowed iff `idempotent_by_key` or
     `reconcile_by` is `key` or `order_diff`. A verify binding is allowed iff it can look up by key,
     or it is under `order_diff` and implements `list_returns_for_order`. With `reconcile_by="none"`
     a write binding is refused unless the owner accepts manual-only writes (D10).
   - Per-order lock: reuse the F-01 unresolved-order guard (`order_operation_unresolved`). For
     `order_diff` it must become an atomic claim (a row lock or a unique partial index), not a
     check followed by a write.
   - Snapshot: the provider return ids on the order before dispatch are persisted in the operation
     request JSON next to `connector_pin`. The `order_diff` verifier takes the operation and accepts
     exactly one new return that matches the bound lines. Anything else stays `unresolved` for
     manual review.
4. **Return evidence.** `ReturnEvidence(provider_return_ref, order_id, customer_id, status, lines, fees, created_at)`
   uses a normalized `status` of `requested | open | closed | declined | canceled`, and is
   verified field by field against the plan (see the readback section of the Shopify research note).
   The verified status is `open` for `returnCreate` and `requested` for `returnRequest` (D7).
   `declined` and `canceled` are `InvalidEvidence`.
5. **Errors.** A connect failure before anything is sent is `SafePreDispatchFailure`. Only a read
   timeout or a 5xx after the request was sent is `AmbiguousOutcome`.
6. **Upgrading pins.** Setting `CONTRACT_VERSION` to `"2"` fails v1 pins closed, so unresolved v1
   operations must be drained first, or the registry must keep accepting v1 pins. Bumping the
   Shopify `api_version` (D5) needs the same drain step.

Migration: v1 adapters (including `DemoConnector`) adapt by mapping whole-order to a single
synthetic line and USD to `Money(…, "USD")`. Public request and response models and OpenAPI
change only at ratification, coordinated by the integration lead.

Implementing v2 waits on owner decisions: currency and fee policy (D8) for Money, and the provider
(D1) and write path (D7) for line items and `order_diff`.

## Adapter registration

The adapter registers as a `ConnectorConfig` with `kind="shopify"` in the per-company profile
(`gateway/company.py`). Its `settings` (str/int/bool only, with no secret-looking keys) are
`shop_domain` (must match `^[a-z0-9-]+\.myshopify\.com$`), `api_version` (pinned), and, under
v2, an optional `reconcile_by` that may only downgrade `order_diff` to `none`. There is no
`write_enabled` setting: writes are gated by binding the write role, which v1 refuses for Shopify.
The Shopify credential is named only by the separate `credential_ref` field, and the profile never
holds a secret value. If that reference is unset or resolves to an empty value, the connector
stays unbound with status `missing_credentials`, and every capability bound to it stays
unavailable (fail closed). Until a
`shopify` factory is registered, `kind="shopify"` is an unsupported kind: the gateway refuses to
start with a profile that names it and never falls back to demo commerce (fail closed).
