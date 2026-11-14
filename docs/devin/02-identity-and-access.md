# Bot 02 — Delegated customer access and operator authentication

Replace demo-only identity for the selected pilot environment while preserving the isolated local demo. Follow `docs/devin/README.md`; coordinate identity contracts with 00/03 and console sessions with 06.

## Ownership

Own `gateway/auth.py`, new `gateway/identity/`, and `tests/identity/`. Bot 03 owns persistent schema/migrations; submit grant requirements to it. Shared app, config, and model edits require a slot from 00.

## Prerequisites

The human owner must select the established identity provider, tenant/client registration, operator login approach, and customer-to-commerce-account verification method. Until then, deliver provider-neutral context/grant contracts and adversarial tests; do not build an authorization server or claim fixture tokens establish consent.

## Work

- Define grants binding tenant, client, customer, scopes, allowed resources, consent timestamp, expiry, and revocation. Recheck current grants on protected results, replay, cache access, and immediately before execution.
- Integrate the selected provider using its supported libraries and current official documentation. Validate signature, issuer, audience, lifetime, and scopes; use the provider's secure authorization-code/PKCE flow where applicable.
- Authenticate operators independently with explicit viewer/reviewer/policy-editor/connector-admin permissions. Preserve the customer's fee/resource limits even when an operator approves.
- Keep incoming agent credentials separate from connector credentials. Prevent fallback to fixed demo keys in pilot configuration.
- Define session expiry/logout/revocation and applicable cookie/CSRF defenses. Expose only the authenticated context required by the console.

## Acceptance

Test wrong issuer/audience/signature, expired/not-yet-valid credentials, revoked grants, missing scopes, cross-tenant/customer IDs, operator/agent confusion, replay/cache disclosure, and revocation between plan and execution. Verify actual provider sandbox login/consent only when configured; distinguish it from mocked token tests.

Deliver setup requirements without secrets, a threat-boundary explanation, grant schema requirements for 03, session contract for 06, and unresolved identity release gates.

## Website, integration, and company-agent trust contract

Extend the authenticated context to website/connection/source/lab/journey records. Distinguish company operator, agent client, delegated customer, provider account, and connector credential. The inbound MCP server and outbound MCP/API/workflow connections use separate audiences and credentials. An operator's valid store connection does not establish a customer's delegation.

Implement account-bound OAuth initiation/callback state or the selected supported key flow with the connection service. Report verified account ID, granted scopes, expiry and reauthorization requirements without exposing secrets. Reject callback session/tenant confusion, wrong-account reconnect and replayed state. Grant website inspection no authority to access private data.

Define role permissions for connection admin, knowledge source publication, structured policy publication, lab read/preview/write, action approval, trace export, capability enablement and optimization review. Customer-agent MCP tools must not expose these operator powers. Recheck grant/resource scope for company knowledge retrieval, cached answers, clarification continuation and each dispatched step.

Acceptance must include cross-tenant connection/source/lab IDs, fake website ownership hints, compromised planner output, revoked delegation after planning, operator-only MCP tools, and secret-free connection/trace exports. Work with bot 09/12/13/14/16; core specifications are `docs/company-agent-platform.md` and `docs/website-integrations.md`.
