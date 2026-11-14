# Shopify Admin GraphQL `2026-10`: candidate provider research

**Candidate, not selected (decision D1).** Researched from official Shopify documentation on
2026-11-13. Nothing here has been run against a store. Docs base:
`https://shopify.dev/docs/api/admin-graphql/2026-10/`.

## Version pinning

- Shopify releases API versions quarterly. When this was researched, `2026-10` was the latest
  stable version (accessible until 2027-10-16) and `2027-01` was the release candidate.
  ([versioning](https://shopify.dev/docs/api/usage/versioning))
- The endpoint is `POST https://{shop}.myshopify.com/admin/api/2026-10/graphql.json`, with the
  token in `X-Shopify-Access-Token`. The adapter must check the `X-Shopify-API-Version` response
  header and fail closed if it differs, because Shopify silently falls forward once a version is retired.
- GraphQL errors usually come back with HTTP `200`. Classify failures by inspecting `errors[]`,
  `extensions.code`, and `userErrors[]`, not by HTTP status alone.
  ([status and error codes](https://shopify.dev/docs/api/admin-graphql#status-and-error-codes))

## Credentials and scopes

- **Client credentials grant.** Works only when the app and the store belong to the same Shopify
  organization. `expires_in` is always `86399`, so tokens last 24 hours and must be cached and
  refreshed before expiry. The `scope` parameter is ignored, and the token carries every scope the
  installation granted, so read the `scope` in the response and fail closed if it is broader than
  the minimal set. ([client credentials](https://shopify.dev/docs/apps/build/authentication-authorization/access-tokens/client-credentials-grant))
- The gateway authenticates to Shopify with its own credential, resolved from `credential_ref`.
  It never forwards an incoming agent token as a Shopify credential.
- **Minimal scopes** ([access scopes](https://shopify.dev/docs/api/usage/access-scopes)):

  | Phase | Scopes | Note |
  | - | - | - |
  | Read pilot | `read_products`, `read_orders` | `read_orders` only covers orders from the last 60 days. Add `read_all_orders` if the return window needs older orders (no Shopify approval for apps in the merchant's own organization). |
  | Return readback | `read_returns` | needed by the `return` query and `Order.returns` |
  | Write pilot | `write_returns` | only after the gate in [README](README.md#write-enablement-gate) |

  `write_orders` is not requested, and refund mutations (`refundCreate`, `returnProcess` with
  refunds) are out of scope. No money moves.
- `currentAppInstallation { accessScopes { handle } }` returns the scopes the installation
  actually granted. Use it as a startup check.
- **Protected customer data.** Level 1 excludes name, address, email, and phone. Custom and
  organization apps always have it available, and public apps need review.
  ([protected customer data](https://shopify.dev/docs/apps/launch/protected-customer-data))
  Ownership checks only need `Order.customer.id`.

## Operations

All operations are fixed GraphQL documents compiled into the adapter, with only variables
supplied at runtime. There are no free-form queries and no agent-supplied URLs.

### Catalog read: `products`

`products(first:, query:)` returns `id`, `title`, `status`, and
`variants { id, sku, price, inventoryQuantity }`. It is not customer-scoped, and the gateway
still applies tenant scope and its result cap.

### Order read and ownership: `order(id:)`

The query selects `id`, `name`, `customer { id }`, `currencyCode`, `displayFulfillmentStatus`,
`processedAt`, `cancelledAt`, `returnStatus`, and `returns(first:) { nodes { id status } }`.
Ownership holds only if `customer.id` equals the mapped customer GID (decision D4). A mismatch
and a missing order both map to `resource_not_accessible`, so the response reveals nothing about
other customers' orders.

### Eligibility read: `returnableFulfillments(orderId:)`

This returns `ReturnableFulfillment { id, fulfillment { id }, returnableFulfillmentLineItems { quantity, fulfillmentLineItem { id, lineItem { id, sku } } } }`.
Here `quantity` is the quantity still available to return, so Shopify has already subtracted
returned quantities. The approved plan binds each `fulfillmentLineItemId` and quantity. Execution
re-reads this immediately before the write, and any drop becomes a `KnownRejection` (changed eligibility).
([returnableFulfillments](https://shopify.dev/docs/api/admin-graphql/2026-10/queries/returnableFulfillments))

### Write: `returnCreate(returnInput: ReturnInput!)`

([returnCreate](https://shopify.dev/docs/api/admin-graphql/2026-10/mutations/returnCreate))

- Requires `write_returns`. The order needs at least one fulfilled, unrefunded line item.
- Creates the return in the `OPEN` state with a reverse fulfillment order. **Shopify assumes the
  return was already approved elsewhere**, which matches the gateway's approval binding.
- `ReturnInput` has `orderId: ID!` and `returnLineItems: [ReturnLineItemInput!]!`
  (`fulfillmentLineItemId: ID!`, `quantity: Int!`, optional `returnReasonDefinitionId`,
  `returnReasonNote` up to 255 characters, and `restockingFee`). It also takes an optional
  `returnShippingFee`, plus `exchangeLineItems` and `requestedAt`.
- Fees are only sent when decision D8 approves them. Exchanges are not sent.
- The payload is `return { id status }` and `userErrors { field message code }`, where `code` is a `ReturnErrorCode`.
- The alternative is [`returnRequest`](https://shopify.dev/docs/api/admin-graphql/2026-10/mutations/returnRequest).
  It creates the return as `REQUESTED`, and the merchant approves it in Shopify (decision D7).
  It has the same idempotency gap.

### Authoritative readback: `return(id:)` (requires `read_returns`)

The query selects `id`, `name`, `status`, `createdAt`, `order { id customer { id } }`,
`totalQuantity`, `returnLineItems { quantity fulfillmentLineItem { id } }`, and
`returnShippingFees`. Verification requires all of these:

- `order.id` and `order.customer.id` match the plan.
- The set of `(fulfillmentLineItem.id, quantity)` pairs equals the plan exactly.
- `status` is `OPEN` (or `REQUESTED` under `returnRequest`).
- Fees and currency are within the approved bounds.
- The return is not `CANCELED` or `DECLINED`.

Any missing or extra field fails as `InvalidEvidence`.
Status transitions are described in [returns apps](https://shopify.dev/docs/apps/build/orders-fulfillment/returns-apps#return-statuses).

## Idempotency and lost-response reconciliation

- Shopify's `@idempotent(key:)` directive exists only on mutations whose documentation says so.
  Keys are tracked for 24 hours. A concurrent duplicate returns `IDEMPOTENCY_CONCURRENT_REQUEST`,
  and the same key with different parameters returns `IDEMPOTENCY_KEY_PARAMETER_MISMATCH`.
  ([idempotency](https://shopify.dev/docs/api/usage/idempotent-requests))
- **`returnCreate` and `returnRequest` do not document `@idempotent`.** The 2026-04 list of
  mutations that require idempotency (`refundCreate` and the inventory and location mutations)
  does not include them.
  ([changelog](https://shopify.dev/changelog/making-idempotency-mandatory-for-inventory-adjustments-and-refund-mutations))
- `Return` has no metafields and no client or external reference, so the gateway's operation key
  cannot be stored on, or looked up from, the provider resource.
- Proposed reconciliation, which requires decision D7's concurrency agreement and sandbox proof:
  1. Hold a per-order lock in the gateway, so only one in-flight return operation runs per order.
  2. Before the write, persist the operation intent together with a snapshot of `order.returns` IDs.
  3. After an ambiguous outcome, re-read `order.returns`. If exactly one new return matches the
     plan's line items and quantities, it is a verified candidate. If none appears after the
     settle window, absence is not authoritative: stay `unresolved`. If there are several, or the
     match is inexact, the outcome is `unresolved` and goes to manual review.
  4. Never re-send `returnCreate` while an operation is unresolved.

## Limits and throttling

([GraphQL Admin rate limits](https://shopify.dev/docs/apps/build/apis/graphql-admin/rate-limits), [API limits](https://shopify.dev/docs/api/usage/limits))

- Limits use a leaky bucket of cost points per app and store. The restore rate is 100 points/s on
  Standard, 200 on Advanced, 1000 on Plus, and 2000 on enterprise plans.
- A mutation costs 10 points, an object 1, and a connection is sized by `first`. A single query
  may not exceed 1000 points. Input arrays cap at 250 items.
- Throttling comes back as `errors[].extensions.code = THROTTLED` with
  `extensions.cost.throttleStatus`. Reads back off (Shopify recommends at least 1 s) and then
  surface `rate_limited`. A throttled **write** was rejected before execution, so it is a
  `SafePreDispatchFailure`. Only a timeout or a 5xx after dispatch is ambiguous.

## Error classification against contract v1

| Provider signal | v1 error |
| - | - |
| `userErrors.code` `NOT_FOUND`, `INVALID`, `INVALID_STATE`, `ALREADY_EXISTS`, `GREATER_THAN*`/`LESS_THAN*`, `MISSING_PERMISSION` | `KnownRejection` |
| Connect failure before anything was sent, `THROTTLED`, HTTP 401 or 403 (invalid or expired token), cost limit exceeded, an `X-Shopify-API-Version` mismatch on a read | `SafePreDispatchFailure` (nothing executed) |
| An `X-Shopify-API-Version` mismatch on a write (the mutation already ran under the other version), a read timeout after the request was sent, HTTP 5xx, `INTERNAL_ERROR`, a 200 without `return` and without `userErrors` | `AmbiguousOutcome` |
| Readback missing fields, wrong customer or order, line item or quantity mismatch, unexpected status | `InvalidEvidence` |
| `return(id:)` or `order(id:)` unavailable or throttled during reconciliation | `VerificationUnavailable` |

These classifications come from documentation and must be confirmed in the sandbox (see the gate).
