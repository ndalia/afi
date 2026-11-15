# AFI hosted staging

A single-host Docker deployment for online validation: AFI in configured OIDC mode, Keycloak in production server mode, PostgreSQL, HTTPS through Caddy, and a separate private fixture merchant. This is staging infrastructure, not a production availability or compliance claim. The initial company is explicitly fictional; no real refund, shipment or purchase is performed.

## Required deployment inputs

Choose a dedicated host/account, region and spending budget. Use a Linux host with Docker Engine and Compose v2, at least 4 GiB memory, persistent disk, and two DNS names you control. Point both DNS A records at the host. Open inbound TCP80/443; keep administrative SSH restricted to your administrators. Do not publish PostgreSQL, the gateway container, the fixture merchant, or port8443. DNS and hosting are not provisioned by this bundle.

## Prepare and launch

Use the exact reviewed AFI revision containing this directory. Generate configuration **on the host**, inside a private checkout directory. No local test passwords are reused:

```bash
python3 scripts/hosted_setup.py prepare \
  --afi-domain YOUR-AFI-HOST --login-domain YOUR-LOGIN-HOST
cd deploy/hosted

docker compose --env-file generated/.env build
docker compose --env-file generated/.env up -d postgres
docker compose --env-file generated/.env run --rm bootstrap
docker compose --env-file generated/.env up -d
```

Generated configuration contains database passwords, a confidential OIDC client secret, and random staging account passwords. Its directory is0700; `.env` and `credentials.json` are0600. Config files mounted into nonroot containers are0644 within that private directory. Keep the enclosing checkout private, back up secrets securely, and never commit or print generated files. `prepare` refuses to replace existing configuration. Re-running bootstrap preserves data but reprovisions fixture mappings and invalidates their AFI sessions.

The runtime gateway has only the restricted application database credential. Bootstrap alone receives the PostgreSQL owner credential. Keycloak uses a different database/user. TLS certificates and databases persist in Docker volumes. The Keycloak administration interface is blocked at the public proxy and has no host port. Administrators use the Admin CLI from an SSH session on the host, not public registration:

```bash
docker compose --env-file generated/.env exec keycloak \
  /opt/keycloak/bin/kcadm.sh config credentials \
  --server http://localhost:8080 --realm master --user afi-admin
```

Enter the generated admin password at the prompt; omit it from command arguments. Create a permanent administrative account and retire the bootstrap administrator before onboarding real people. Keycloak's [Admin CLI](https://www.keycloak.org/docs/latest/server_admin/index.html#admin-cli) is the management route for this staging topology.

Caddy resolves internally under the public hostnames. Its private8443 listener gives the fixture merchant a verified TLS connection, while that port has no host binding. Public traffic on443 always reaches the AFI service, not the merchant's admin API. Caddy access logging is disabled so callback query codes are not recorded. Preserve AFI's redacted application logging; do not add query/header/body logging at an outer proxy.

## Verify online

1. Check `https://YOUR-AFI-HOST/healthz` reports `mode=oidc`, and `https://YOUR-LOGIN-HOST/realms/afi/.well-known/openid-configuration` reports that exact issuer. Let Caddy finish certificate issuance; never bypass certificate errors.
2. Privately read `generated/credentials.json` on the host. Sign in as `operator` at AFI and `customer` at `/delegate`. Keycloak may reuse SSO; use a separate browser profile for each identity, or restart its login to choose another account.
3. Consent to the staging assistant, selecting `orders.track` and `returns.create`, order `ord_1001`, and a short expiry. The key is displayed once; put it directly into your agent's secret configuration.
4. From a separate machine with AFI's MCP extra installed:

   ```bash
   read -s AFI_AGENT_TOKEN
   export AFI_AGENT_TOKEN
   python examples/clients/mcp_client.py --url https://YOUR-AFI-HOST/mcp/ \
     --scenario return --key online-return-001
   ```

5. Verify pending approval and no provider write, approve the exact plan as operator, then inspect the verified receipt. Compare its operation and return IDs with the fixture merchant's private admin record from inside the host; never expose that admin endpoint publicly.
6. Replay the same key/payload and verify the same intent and one provider record. Revoke the grant, repeat the MCP call and verify authorization fails. Unset the agent token. Test logout, an unmapped user and an unauthorized order as negative cases.
7. Inspect a public website from Company setup. Its report must still say private access and write readiness are false. This is discovery evidence, not an integration.

Record the deployed commit, real URLs, test results and any failed checks before inviting a business. A healthy process alone is not proof that login or execution works.

## Connect the first business

The implemented outbound adapter is the typed **AFI HTTP commerce contract**, not an automatic Shopify/CRM connector. Review [the HTTP contract](../../docs/commerce-connectors.md) and the existing `gateway/commerce/http_connector.py` before choosing a provider. An arbitrary website URL or generic webhook cannot satisfy that contract by itself.

Start with an authorized business sandbox and `products.search` or `orders.track`. Create a separate tenant/company JSON in `generated/companies`, use reviewed HTTPS adapter endpoints, and reference a new secret environment variable for that business. Add that secret only to the gateway and trusted bootstrap configuration, never to Keycloak claims or frontend code. Re-run bootstrap to register tenant/policy/connector versions, then restart AFI. Bootstrap creates only the staging fixture identities; provision the business operator and verified commerce-customer mappings separately with the owner-only `scripts/provision_identity.py` workflow.

Do not map a public site's email address to a commerce customer without proof. Obtain written authorization, the sandbox account, required API scopes and an authoritative readback method. Verify tenant/customer isolation and read results first. Add `returns.create` only after its adapter's idempotency, reconciliation, approval, limits and postcondition checks pass. Preserve uncertain outcomes across restarts; revocation cannot undo a completed provider action.

## Stop, back up, and recover

`docker compose --env-file generated/.env down` stops containers and retains volumes. Never use `down -v` as an operational reset. Back up PostgreSQL, the fixture merchant's SQLite file, generated configuration and Caddy state together; test restoration in a separate stack. Before any deployment, record the previous image tag/commit and take backups. Schema rollback is a reviewed migration operation, not an automatic image rollback. Reconcile pending provider operations after restore rather than recreating them.

This one-host staging bundle has process-local request limits and a single failure domain. Before handling real customers, add managed backups and a restore drill, monitoring/alerts, a shared limit backend for replicas, identity lifecycle/email recovery, secret rotation, and reviewed hosting/network ownership. Hosted verification is pending until the cloud project, budget and domains are selected.

Keycloak settings follow the official [production](https://www.keycloak.org/server/configuration-production) and [reverse proxy](https://www.keycloak.org/server/reverseproxy) guidance. The initial deployment uses `start`, durable PostgreSQL, an exact HTTPS hostname and proxy-overwritten forwarded headers.
