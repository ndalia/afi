# Identity and delegated access contracts (bot 02)

Identity contracts and a configured OIDC browser-login/customer-consent implementation. See [production setup](../../docs/production-identity.md). The app now wires durable sessions, owner-provisioned account mappings and revocable customer grants into the engine and MCP path. Actual external identity-provider configuration/login has not been verified; signed fake-issuer and real PostgreSQL tests provide the current evidence. Default demo mode still uses fixture keys.

## Modules

| Module | Contract |
| --- | --- |
| `tokens.py` | `TokenPolicy` + `verify_bearer`: issuer, audience, `exp`/`nbf`/`iat` with bounded leeway, maximum lifetime, subject, tenant, client, scopes. Signature/algorithm checks are a pluggable `SignatureVerifier` supplied by the selected provider's library. |
| `grants.py` | `Grant` (tenant, client, customer, scopes, allowed resources, consent time, expiry, revocation), `check_grant`, `GrantStore` protocol, `InMemoryGrantStore`, `revalidate(store, tenant_id, grant_id, capability, now)` for workers without an HTTP request. |
| `context.py` | `AgentContext` and `OperatorContext`, both exposing `tenant_id, principal_id, role, customer_id, scopes` (as the demo `Principal` does) plus `grant_id, client_id, permissions`. `OperatorPermission`: `viewer`, `reviewer`, `policy_editor`, `connector_admin`, `knowledge_publisher`, `policy_publisher`, `lab_reader`, `lab_previewer`, `lab_executor`, `trace_exporter`, `capability_admin`, `optimization_reviewer`. |
| `authenticators.py` | `AgentAuthenticator` (token → current stored grant → context; `recheck` before protected work) and `OperatorAuthenticator` (distinct audience, provider roles → explicit permissions). |
| `oauth_state.py` | Single-use connection authorization state: `issue_state` stores only a digest bound to tenant, operator session, adapter, connection and expected account (reconnects) with a ≤ 15 min TTL; `consume_state` burns it atomically, then rejects expiry and tenant/session/adapter mismatch; `require_expected_account` rejects a reconnect that lands on a different provider account (`account_mismatch`). No OAuth client or credentials. |
| `tool_catalog.py` | `ToolSpec` (exactly one of agent scope or operator permission) and `visible_tools(context, tools)`: agent tokens never see operator tools, and operators never see customer-delegated tools. For the MCP adapter (bot 09). |
| `http.py` | `require_permission(permission, operator)` builds a FastAPI dependency on the app's operator dependency. A missing permission returns 403 `{"code": "permission_required", "permission": ...}`. `session_view(context)` gives the `GET /v1/session` body `{tenant_id, operator_id, permissions, expires_at}`. |
| `demo.py` | The demo keys expressed as revocable grants, plus `demo-viewer-key` (viewer) and `demo-reviewer-key` (viewer, reviewer) next to `demo-operator-key` (all permissions). Raises outside demo mode. |

## Threat boundary

- **Agent ≠ customer ≠ operator.** An agent context is a client acting for one customer under one stored grant. An operator context has no customer, grant, or agent scopes. Agent and operator tokens must use different audiences (`require_distinct_audiences`), so neither can be replayed as the other.
- **Tokens prove authentication, grants prove delegation.** A valid token without a current grant for `(tenant, client, customer)` is rejected. Effective scopes are the intersection of token and grant scopes; a recheck never widens them.
- **Revocation is read from the store, not the token.** `recheck`/`revalidate` re-read the grant before protected results, idempotent replay, cache access, and immediately before execution. A grant replaced by a new one invalidates contexts bound to the old id.
- **Nothing in the request body is authority.** Tenant, client and customer come only from verified claims and the stored grant. A customer ID from an agent is at most a lookup hint.
- **Resource allow-lists narrow, never replace, ownership checks.** `allowed_resources=None` means "whatever trusted business data says the customer owns".
- **No fallback.** Pilot authenticators never accept demo keys; `DemoIdentity` refuses to start outside demo mode. Errors never contain token text or verifier exception messages.
- **Operators cannot widen customer limits.** Operator permissions authorize business-side decisions only; the customer's fee ceiling and resource limits still apply (enforced by the engine).
- **Incoming agent credentials are separate from connector credentials.** Nothing here touches provider/connector secrets.

## Grant schema requirements (for bot 03)

One `grants` table, tenant-scoped:

| Column | Type | Notes |
| --- | --- | --- |
| `tenant_id` | text, not null | Part of every key and lookup |
| `id` | text, not null | Unique per tenant; recorded on intents and operations as `grant_id` |
| `client_id` | text, not null | Agent client identifier from the provider |
| `customer_id` | text, not null | Provider subject inside the tenant |
| `scopes` | text[] / JSON array, not null | Capability ids |
| `allowed_resources` | text[] / JSON array, nullable | `null` = any owned resource |
| `consented_at`, `expires_at` | timestamptz, not null | `expires_at > consented_at` |
| `revoked_at` | timestamptz, nullable | Set once; a later revoke must not move it later |
| `created_at`, `updated_at` | timestamptz | Audit |

Constraints and access: primary key `(tenant_id, id)`; at most one *active* grant per `(tenant_id, client_id, customer_id)` (partial unique index where `revoked_at is null`); lookups `find(tenant_id, client_id, customer_id)` returning the active grant and `get(tenant_id, grant_id)`; `revoke(tenant_id, grant_id, at)`. Reads used for rechecks must not be served from a cache. The pre-execution recheck locks the grant row `FOR SHARE` in the same transaction that marks the operation `dispatching`, and `revoke` takes `FOR UPDATE` on that row, so a revocation that commits first blocks the external write and one that waits sees the operation already dispatching. Consent evidence (provider consent id, consent text version) should be stored by reference once the provider is chosen.

## Operator session contract (for bot 06)

Proposed defaults, to be confirmed with the selected operator login approach:

- Server-side session record: `id, tenant_id, operator_id, permissions, created_at, last_seen_at, expires_at, revoked_at`. The browser holds only an opaque session id.
- Cookie `__Host-gateway_session`: `Secure; HttpOnly; SameSite=Strict; Path=/`, no `Domain`.
- Idle timeout 15 minutes, absolute lifetime 8 hours; logout and operator deprovisioning set `revoked_at` and are checked on every request.
- CSRF: unsafe methods require an exact `Origin` match to the console origin plus a per-session CSRF token header.
- The console receives only `{tenant_id, operator_id, permissions, expires_at}`; never tokens, grant contents, or other operators.
- Route permissions: GET intents/metrics/policies/workspace = `viewer`; approval and reconcile = `reviewer`; PATCH policies = `policy_editor`; connector configuration = `connector_admin`. The other permissions are enforced when their routes land: source publish/refresh/revoke = `knowledge_publisher`; structured policy publication = `policy_publisher`; lab runs = `lab_reader` / `lab_previewer` / `lab_executor` by mode; trace and lab report export = `trace_exporter`; profile and capability enablement writes = `capability_admin`; optimization proposals = `optimization_reviewer`. None of these can be granted to an agent token.

## Setup requirements (no secrets)

When a provider is selected, configure per environment: issuer URL, JWKS/metadata URL, agent audience, operator audience (different), tenant claim name, client claim name, scope claim name, operator role claim and role → permission mapping, clock leeway (≤ 300 s), maximum token lifetime. Use the provider's authorization-code flow with PKCE for public agent clients and its supported library for signature verification with a fixed algorithm allow-list.

## Open human decisions (release gates)

1. Identity provider and its sandbox tenant.
2. Tenant and agent-client registration model (who registers clients, how tenant is carried in tokens).
3. Operator login approach (provider SSO, roles source).
4. Method for verifying that a delegated customer maps to a specific commerce account.
5. Consent UX and consent-text versioning.

Provider-independent login, consent and runtime enforcement are implemented and tested. The actual-provider login and consent release gate remains open until issuer/client/callback/account mappings are supplied and exercised with the real provider. The deployed flow uses opaque customer-granted agent keys and server-side browser sessions; the provider-issued bearer/audience helpers above remain available contracts, not an OAuth server or automatic client registration service.
