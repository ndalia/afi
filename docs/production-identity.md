# Provider login and customer delegation

## Implementation status

AFI now implements OIDC authorization-code login with PKCE, verified RS256 ID tokens, browser-bound single-use state/nonce, durable server-side sessions, local account mappings, registered agent clients, customer consent, scoped opaque agent credentials, and revocation checks across reads, cache, replay, approval and worker dispatch. PostgreSQL stores deployed identity/session/grant state. The default fixture demo remains available.

These mechanisms have been tested with signed fake-issuer responses, real disposable PostgreSQL databases, and an actual local Keycloak browser login. The [repeatable login lab](local-login-lab.md) verifies consent, MCP requests, operator approval, a separate fixture merchant's verified result, and revocation. Hosted login and a real merchant account remain unconfigured.

## Selected provider: Keycloak

Keycloak is the selected provider. The running lab uses a separate `afi-test` realm with published test accounts. Keep that realm local. For hosted AFI, create a separate realm and web client with these settings:

The [hosted staging bundle](../deploy/hosted/README.md) generates this separate realm, unique credentials, a private fixture merchant and TLS routing. Its image, bootstrap and production-mode services have been checked locally; online deployment is pending cloud and DNS selection.

| Setting | Hosted value |
| --- | --- |
| Issuer | `https://YOUR-LOGIN-HOST/realms/afi` |
| Client ID | `afi-web` |
| Client authentication | On; store the secret using `AFI_OIDC_CLIENT_SECRET` |
| Standard authorization-code flow | On |
| PKCE method | S256 |
| Implicit flow / direct access grants | Off |
| Valid redirect URI | Exact `https://YOUR-AFI-HOST/auth/callback` |
| Web origin | Exact `https://YOUR-AFI-HOST` |
| ID-token signing algorithm | RS256 |

Use the JSON example below with these values and provision verified Keycloak user IDs as subjects. AFI membership remains in its own account mappings. Configure Keycloak with HTTPS, a fixed hostname and durable database, following the [official production guide](https://www.keycloak.org/server/configuration-production) and [client administration guide](https://www.keycloak.org/docs/latest/server_admin/index.html#_oidc_clients). Hosting and domain selection are still needed before this can be deployed.

Customer agent credentials are application-specific opaque bearer keys, issued once after explicit consent and stored only as digests. They are **not** an OAuth authorization-server implementation. The MCP transport accepts them through the same service, but standards-based MCP OAuth discovery/authorization interoperability remains a separate integration gate. Incoming identity-provider tokens are never forwarded to business connectors.

## Configure your existing provider

We need the provider name/issuer URL, an AFI web-client registration, a permitted HTTPS AFI origin, and its registered callback. Do not paste passwords or client secrets into chat.

1. Register `https://YOUR-AFI-ORIGIN/auth/callback` exactly with your existing OIDC provider. Enable authorization code, PKCE S256, and the `openid email profile` scopes. This version supports RS256 ID tokens and query-mode callbacks; provider-specific alternatives require an explicit adapter/test.
2. Copy [the public configuration example](../identity/example.json), replace issuer/client/origin, and point `GATEWAY_IDENTITY_CONFIG` at it. Configure discovery URL only if your provider requires one. The configured issuer must match discovery and token issuer exactly.
3. Put the client secret in the deployment's secret environment as `AFI_OIDC_CLIENT_SECRET`, or change `client_secret_ref` to another environment reference. Do not put secret values in JSON, source, shell arguments, frontend storage, logs, or screenshots.
4. Configure separate PostgreSQL application and migration/owner connections, then migrate and provision the company. Use a non-mock company profile with a registered adapter. A missing business connector credential leaves its capabilities unavailable; there is no demo fallback.
5. Provision operator/customer mappings from verified provider subjects using the owner-only CLI below. Neither email text nor provider-supplied role/tenant claims grant a local workspace role automatically.

```bash
python -m pip install -e '.[identity,postgres,mcp]'
python -m gateway.persistence.migrate up

# Set connection URLs through your environment/secret manager, not command-line secrets:
# GATEWAY_MIGRATION_DATABASE_URL = owner connection
# GATEWAY_DATABASE_URL = restricted application connection
# GATEWAY_IDENTITY_CONFIG = path to non-secret OIDC JSON
# GATEWAY_COMPANY_CONFIG = path to the reviewed business profile
# AFI_OIDC_CLIENT_SECRET = provider-issued client secret

GATEWAY_DEMO=false GATEWAY_MCP_ENABLED=true python -m uvicorn gateway.app:app \
  --host 127.0.0.1 --port 8000 --no-access-log
```

Serve behind trusted TLS infrastructure at the configured origin. Do not forward arbitrary Host/Origin values or expose an unreviewed proxy. The application disables Uvicorn's default access logger for identity mode so authorization-code query parameters cannot be logged; AFI's structured access logger omits queries and bodies. Reverse proxies must also redact callback queries. In identity mode, the MCP SDK Host/Origin allowlist is set to the validated AFI public origin, without disabling transport security. Default demo mode retains the SDK localhost allowlist. Test your reverse-proxy Host/Origin handling and a configured remote agent client before deployment.

Without explicit OIDC, PostgreSQL and company configuration, `GATEWAY_DEMO=false` refuses startup. Mock company profiles and demo connectors are refused in that mode. SQLite-backed identity is a test fixture injected in Python, not a deployment fallback.

## Provision identities and clients

The owner connection is required. The application role cannot create or alter account/client mappings. Obtain subjects from the provider's trusted administration tools; AFI cannot infer a business customer ID from a public website or an email address.

```bash
python scripts/provision_identity.py account \
  --issuer https://YOUR-ISSUER --subject YOUR-OPERATOR-SUBJECT \
  --role operator --tenant YOUR-TENANT \
  --permission viewer --permission reviewer --permission policy_editor

python scripts/provision_identity.py account \
  --issuer https://YOUR-ISSUER --subject YOUR-CUSTOMER-SUBJECT \
  --role customer --tenant YOUR-TENANT --customer VERIFIED-COMMERCE-CUSTOMER-ID

python scripts/provision_identity.py client \
  --tenant YOUR-TENANT --client assistant-one --name 'My assistant' \
  --scope products.search --scope orders.track
```

Register write scopes only for a concretely authorized workflow. Customer mappings must be proven against the business's account system. The first version maps each provider subject/role to one workspace; multi-workspace selection is not implemented. Changing a mapping invalidates its existing sessions and requires a new login. Deactivating a customer or client blocks its effective delegation authority for new work and undispatched operations.

## Operator sign-in

The console detects OIDC mode and shows provider sign-in. After the callback it uses an opaque `Secure; HttpOnly; SameSite=Lax; Path=/` cookie. No provider access/ID token or session identifier is saved in browser storage. Permissions come from current server-side membership. Sessions have bounded absolute/idle lifetimes; logout revokes the server record. Anonymous login starts have a bounded per-process request/concurrency allowance; deployment edge/shared rate controls are still required. Expired browser state is purged on subsequent login starts; deployment retention jobs should also prune expired token digests and preserve required consent/operation evidence.

Unsafe cookie-authenticated operations require the exact configured Origin and the current CSRF token returned by the authenticated session endpoint. A malformed bearer credential never falls back to a privileged cookie. Operators cannot use their session to submit customer-agent requests.

## Customer consent

Visit `/delegate`, sign in, and select a registered client. Review its requested capability scopes, optional order restrictions, and expiry. The UI defaults to read scopes; creating a return must be selected and remains subject to policy and exact operator approval.

Consent is versioned (`afi-v1`) and requires explicit confirmation. AFI derives the customer and tenant from the provisioned authenticated session, not JSON. A stable idempotency key recovers the same grant; changed consent under that key conflicts. One active grant is permitted per customer/client. Revoke an unexpired grant before replacing it. A newly confirmed consent with a fresh request key can retire an expired grant and create its replacement; old intents and keys remain bound to the old grant.

The agent key is shown once and never returned on replay. Give it only to the intended agent through a secure setup channel, not chat or screenshots. If the creation response/key was lost, inspect the existing grant, revoke it, and re-consent with a fresh key. A crash between grant creation and key persistence may leave an unusable grant; this same revoke/re-consent path recovers it without widening authority.

The customer can list and revoke only their own delegations. Expired/revoked/replaced grants and reduced client scopes are rechecked before protected reads, cache hits, replay, approvals and worker dispatch. Order restrictions narrow trusted ownership checks; they never make another customer's order accessible. An already dispatched external action cannot be undone by revocation; inspect/reconcile it under the original operation identity.

## Verification

The tests cover signed ID tokens, nonce/issuer/audience/expiry/algorithm failures, PKCE, browser state replay/confusion, unmapped identities, secure session properties, CSRF, session expiry/offboarding, one-time key storage, scope/resource isolation, replay conflicts, revocation and worker dispatch. PostgreSQL tests verify least-privilege provisioning and configured non-demo operation against a separate fixture provider. See [verification evidence](verification.md) for actual results and skipped checks.

Before a live launch, configure and test the actual identity provider and HTTPS deployment, shared limits, database backups/restore, operational ownership, and an authorized merchant integration. Public URL inspection does not satisfy those gates.

Approval digests now include the exact grant ID. Pending plans created with an older digest definition must be submitted again for fresh approval after upgrade; do not reinterpret an older approval as consent for a newly bound grant.
