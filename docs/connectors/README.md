# Commerce connector research (Bot 05)

Provider research and preparation for the single-merchant pilot adapter described in
[`docs/devin/05-pilot-commerce-adapter.md`](../devin/05-pilot-commerce-adapter.md).

**Status: the authenticated merchant pilot remains research only. No private Admin API
adapter is implemented or verified against an authorized store or sandbox.** Every provider fact below comes from official
documentation and cites the page it came from. None of it has been observed in an actual
response.

That status concerns the authenticated merchant/Admin API pilot described here.
There is now a separate [live public Allbirds catalog test](../local-login-lab.md#test-a-real-public-company)
using the fixed `allbirds_public` read-only connector. It is unaffiliated, requires no
merchant account, and enables no private orders or writes. It does not satisfy the
write-enablement gates below.

| Document | Contents |
| - | - |
| [`shopify-admin-2026-10.md`](shopify-admin-2026-10.md) | Shopify, one candidate provider: the exact Admin GraphQL operations, scopes, auth, limits, idempotency, readback, and errors, pinned to `2026-10` |
| [`contract-v2-proposal.md`](contract-v2-proposal.md) | How the candidate maps to connector contract v1, and a v2 proposal (minor units + ISO 4217, line-item returns) for Bot 01 and the integration lead to ratify |

## Write-enablement gate

Automated `returns.create` against a real provider stays **disabled** until every item below
is checked off with evidence from an authorized sandbox. Fixture or recorded tests do not count.

- [ ] A human has selected the provider, and the merchant has provided an owned test shop (see decisions D1 and D2).
- [ ] Read-only catalog and order access works with read scopes only, before any write scope is requested.
- [ ] Customer ownership is enforced: authorized customer A can read their order, and forbidden customer B gets the same `resource_not_accessible` result as a missing order.
- [ ] Field minimization: the provider queries select no protected name, address, email, or phone fields unless decision D6 allows them.
- [ ] Eligibility reads return returnable quantity per fulfillment line and reject a change in eligibility between approval and execution.
- [ ] The duplicate and lost-response strategy for the exact write mutation is proven in the sandbox. If the provider cannot reconcile safely, the operation stays manual (see the Shopify finding below).
- [ ] Verification checks the intended customer, order, items, quantities, operation reference, fee and currency, and return state against an authoritative readback.
- [ ] Sandbox runs cover expired or revoked credentials, throttling, malformed evidence, and lost-response handling.
- [ ] Contract v2 has been ratified by Bot 01 and the integration lead, and the public schema has been refreshed.

## Key finding

On the Shopify candidate, `returnCreate` does not support `@idempotent`, and the `Return`
object has no client-supplied reference. A lost response therefore cannot be resolved by key.
The only automated way to reconcile it is to serialize writes per order and compare
`order.returns` before and after the write. That requires the merchant to agree that no other
channel creates returns on pilot orders during an operation (decision D7). Until then, an
ambiguous Shopify write must end `unresolved` and go to manual review. It must never be
retried blindly. See [`shopify-admin-2026-10.md`](shopify-admin-2026-10.md#idempotency-and-lost-response-reconciliation).

## Open human decisions

These have no safe default and are recorded here so nobody invents an answer.

| # | Decision | Owner | Blocks |
| - | - | - | - |
| D1 | Pilot provider (Shopify is researched as a candidate, not chosen) | viraj.p | all provider work |
| D2 | Merchant-owned test shop, and in which Shopify organization (client credentials only work for stores in the app's own organization) | merchant + viraj.p | credentials, reads |
| D3 | App type and credential custody: a Dev Dashboard app with client credentials (24 h tokens) or a distributed app, and where the secret lives (only `credential_ref` goes in the company profile) | viraj.p + Bot 02/00 | reads |
| D4 | Customer mapping: how the gateway's authenticated customer maps to a Shopify `Customer` GID | merchant + Bot 02 | ownership checks |
| D5 | Pinned API version (`2026-10` is proposed) and who owns the quarterly upgrade | viraj.p | adapter code |
| D6 | Protected customer data level (level 1 is proposed: no name, address, email, or phone) | merchant | field selection |
| D7 | Write path: `returnCreate` (immediately `OPEN`, approval is ours) or `returnRequest` (`REQUESTED`, merchant approves in Shopify), plus the concurrency agreement above | merchant + viraj.p | write enablement |
| D8 | Region and currency, eligible line-item scope (for example, no exchanges or gift cards), return window, and approved fees (return shipping and restocking) as provider-side amounts | merchant | policy, fee bounds |
| D9 | Verifier source: the gateway's own readback via the `return` query, or an independent channel such as `returns/*` webhooks | Bot 04 + 00 | verification |
| D10 | Whether to accept manual-only writes: a write binding under `reconcile_by="none"`, where every ambiguous outcome goes to manual review | viraj.p | write enablement |
