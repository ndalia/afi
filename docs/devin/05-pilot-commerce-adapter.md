# Bot 05 — Selected commerce provider adapter

Implement one narrowly authorized merchant integration behind 01's typed contract. Follow `docs/devin/README.md`; work with 00/01/02/04.

## Ownership

Own new `gateway/providers/`, `tests/providers/`, and `docs/connectors/`. Shared capability/model changes require 00's review. Do not modify generic dispatch, auth, or ledger behavior independently.

## Prerequisites

Require the selected provider, merchant-owned test shop, authorized sandbox credentials, customer mapping, API version, region/currency, eligible line-item scope, approved fees/policy, and verifier source. Shopify is a candidate in the PRD, not a confirmed choice. Research and document exact official APIs first; do not invent endpoints or use refund issuance as return creation.

## Work

- Integrate read-only catalog/order access first, proving customer ownership and field minimization before requesting write access.
- Implement the selected eligible return operation with explicit item quantities, already-returned quantities, fulfillment references, and currency. Coordinate any public contract expansion before coding it.
- Document permissions, credentials, timeout behavior, quotas, idempotency availability/retention/concurrency, authoritative readback, consistency delays, and safe/manual recovery for each operation.
- Preserve provider preconditions and the approved fee/resource bounds. Incoming agent tokens never become downstream credentials.
- Implement verification of the intended customer, order/items, quantities, operation reference, fee/currency, and return state. If the provider cannot support safe reconciliation, leave automated writes disabled and report the blocker.

## Acceptance

Demonstrate authorized customer A, forbidden customer B, changed eligibility, duplicate requests, expired provider credentials, throttling, malformed evidence, and lost-response reconciliation. Clearly separate fixture/recorded tests from actual authorized sandbox evidence. No money movement or real customer transactions.

Deliver the pinned provider contract, sanitized fixtures, setup instructions, sandbox evidence if authorized, and remaining write-enablement gates.
