# Bot 05 — Website-linked commerce integration that performs real sandbox actions

## Outcome

A merchant enters its website, selects a supported commerce integration, authenticates the correct store, tests connectivity, and runs product search, private order tracking, and an eligible approved return against that store's sandbox. A success receipt must be backed by provider readback. A website/platform detection result alone does not satisfy this assignment.

Follow [shared rules](README.md), `AGENTS.md`, [website integration requirements](../website-integrations.md), and the connector contract from 01. Coordinate connection onboarding with 02/06/11/12 and execution/recovery with 00/04. You are not alone; preserve others' work.

## Ownership

Own `gateway/providers/`, `tests/providers/`, `docs/connectors/`, and sanitized provider test fixtures. Bot 01 owns generic execution contracts; 11 owns URL inspection; 12 owns connection-test orchestration; 02 owns customer/operator identity. Shared app, model, config, schema, and dependencies require 00's coordination.

## First provider and work that starts now

Use Shopify as the first commerce reference adapter implementation target. Read [the company-agent platform specification](../company-agent-platform.md): the company agent must reach actual business systems through these integrations, rather than merely describe a website. This is an implementation choice for the next milestone, not a claim that a merchant/store is connected today. Confirm the exact API/version/operation support using official provider documentation before coding requests. Build the adapter against deterministic sanitized HTTP fixtures immediately; do not defer all implementation until credentials arrive.

Actual network sandbox tests require the human owner's authorized test store, installation/client configuration, minimal credentials, and test resources. If those are absent, finish executable adapter code, fixtures, setup instructions, and precise missing-input diagnostics. Mark actual connectivity/write evidence `not_run`; never replace it with a fake green connection badge.

## Website-to-store connection flow

1. Receive an inspected website record from 11. Show detected platform and evidence/confidence separately from selected provider.
2. Ask the operator to select/confirm the store identifier. The gateway must verify account identity through the provider; a website domain or email claim is insufficient.
3. Use the selected provider's supported installation/authorization flow. Keep credentials server-side as secret references; bind the callback/session to tenant, operator, requested account, and environment.
4. Retrieve authoritative store/account metadata and granted permissions. Compare the requested store/domain relationship without assuming a storefront's visible host is its admin API host.
5. Save the verified account binding and expose redacted connection state: needs credentials, auth pending, connected read-only, missing scopes, ready for sandbox write, degraded, revoked, or disabled.
6. Run bot 12's connection-test contract. Report each probe and the exact next setup action. Do not declare all capabilities ready because an account-info call passed.
7. Publish only supported capability bindings. Keep write availability separate from connection health and read availability.

## Required capability mappings

| Gateway capability | Provider evidence needed | Completion |
| --- | --- | --- |
| `products.search` | Permitted product records, supported filtering, current price/currency; pagination if needed | Normalized bounded search result with source/time |
| `orders.track` | Verified customer-account ownership plus order/fulfillment/shipping state | Only permitted fields for the delegated customer |
| `returns.create` | Current eligible fulfillment line items/quantities, prior returns, policy, fees/currency, supported create operation | Matching return record from authoritative readback |

Do not substitute creating a support ticket, sending email, issuing a refund, or returning a provider job ID for `returns.create`. If a selected store/API lacks a required operation or reconciliation evidence, show that capability as unsupported/manual and preserve working reads.

## Executable implementation tasks

### Read integration

Implement provider requests behind 01's interface, not SQL replacements scattered through the engine. Normalize opaque IDs without allowing cross-store substitution. Bound search/page size and avoid downloading every customer/order to find one. Filter unnecessary personal details before storage and API return.

Implement trusted customer mapping with 02. Order IDs supplied by an agent are lookup hints, never ownership proof. Test mismatched provider customer IDs, missing mapping, account switch, stale mapping, and revoked delegation.

### Return planning and execution

Expand the reviewed capability contract with 00 where line items, quantities, fulfillment IDs, or explicit currency are needed. Store the exact selected items, quantities, fee/currency, policy and connector/API versions in the plan and approval hash. Re-read mutable eligibility at dispatch; reject changes instead of silently choosing different items or exceeding the customer's fee ceiling.

Document whether the exact provider operation supports idempotency, how keys are scoped, how long retained, how concurrency behaves, and how to find a result after a lost response. Never assume every operation on a provider has the same guarantee. An unsupported guarantee is a capability limitation, not something to invent in local code.

Create the permitted sandbox return only through the gateway operation ledger. Capture provider operation/resource references and reconcile before any ambiguous retry. Verify intended store, customer, order, line items, quantities, fee/currency, and return state. A verifier failure leaves the result unresolved; a connector acknowledgement cannot force success.

### Integration lifecycle

Handle credential expiry/revocation, missing permissions, API version incompatibility, rate limits, provider outages, and uninstall/disconnect. Verify webhook signatures/replay handling only if webhooks are needed; do not treat unsigned incoming events as authoritative permission. Rotation must preserve pending operations' account binding. Disconnect blocks new dispatch and defines how authorized reconciliation can proceed safely.

## CRM, ERP, and workflow integration contracts

Commerce is the first executable vertical slice; the framework must also support the company agent's business-system connections. Coordinate with 00/01 to define reviewed capability contracts for a selected CRM (for example, permitted customer/case lookup or support-case creation), ERP (for example, permitted inventory/order-status lookup), and fixed managed workflow operation. These examples are candidate mappings, not promises that a named vendor/API is already supported.

For each selected integration, provide an executable fixture adapter and operation worksheet using the same connection/test/run/readback path. Choose one additional real system only when account access and an approved use case are supplied; document actual supported operations rather than advertising universal CRM/ERP connectivity. Any create/update requires resource authorization, exact planned fields, stable operation identity, and authoritative readback or an explicit unresolved result. Bot 14's company-agent runtime selects only these published typed capabilities; it never receives a generic unrestricted connector.

A managed workflow acknowledgement or CRM ticket ID cannot be substituted for a commerce return result. Multi-system workflows need explicit step-level evidence and recovery semantics owned by 04/14; do not describe independent side effects as one atomic transaction.

## Provider operation worksheet

Deliver one worksheet per implemented operation under `docs/connectors/`:

- Exact provider API and version, official documentation link, operation/mutation name, required permissions.
- Allowed account/store and input mapping, output fields, customer ownership resolver, line-item/currency semantics.
- Network timeout and provider rate/cost behavior; safe-read retry policy.
- Mutation idempotency scope, retention, concurrent-request behavior, known rejection versus uncertain outcome classification.
- Authoritative verifier query/reference, expected consistency delay, duplicate-detection strategy, unsupported cases.
- Minimal setup steps and how the operator tests/revokes the connection without exposing secrets.

Do not add credentials, tokens, full customer payloads, or real order details to this worksheet.

## Milestones

1. Review current official API support and agree capability mapping with 00/01; publish the operation worksheet.
2. Deliver executable account probe and product/order adapters with sanitized HTTP fixtures.
3. Integrate connection tests and private-customer ownership checks with 02/12.
4. Deliver sandbox return planning/create/readback with failure classification and exact approval binding.
5. When access is supplied, run the real sandbox walkthrough and record evidence separately from fixture tests.

## Acceptance walkthrough

A non-developer operator can follow the documentation to connect the authorized test website/store, see verified account identity and permissions, run read probes, choose test customer A and order A, preview the return, approve the exact plan, and inspect the provider return reference and readback receipt.

Tests must also cover customer B's order, another store, out-of-policy items, excessive quantities, changed fees/currency, already-returned quantities, revoked credentials, missing write scopes, throttling, malformed provider output, and lost responses. Count create attempts and effects. If the provider cannot safely resolve an ambiguous result, demonstrate the unresolved operator case rather than sending another create.

Deliver code, fixture test commands, optional sandbox commands, screenshots of connection/test results, sanitized evidence, and explicit unsupported cases. No money movement, production customer changes, or live launch is authorized by this brief.
