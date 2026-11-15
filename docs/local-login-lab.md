# Local login and delegation lab

This lab runs a real Keycloak OIDC authorization-code flow with PKCE, PostgreSQL-backed AFI sessions and customer delegation, the governed MCP interface, and a separate HTTP fixture merchant. It provides a repeatable end-to-end test without signing up for a hosted identity service or connecting a real merchant account.

All accounts, customer orders and merchant writes here are test fixtures. This is an isolated localhost setup. It does not configure a production identity provider, purchase anything, issue a refund, or connect private systems belonging to a public website.

## One-click scenario dashboard

Run `python scripts/login_lab.py`, then open [Scenario lab](http://localhost:8040/lab). The launcher starts the dedicated Colima runtime automatically when needed; other Docker contexts are left alone. Sign in through Keycloak as the test operator below. After the callback, choose **Scenario lab** in the operator console, then **Run all scenarios**.

Ten checks run automatically: delegated MCP discovery/read, cold read and cache hit, cache expiry, resource/tenant isolation, provider outage, revocation before dispatch, exact approval and verified write, idempotent replay/conflict, lost write response with reconciliation, and revocation of cached access. Select a result to inspect its actual receipt, request IDs, error status and provider-call evidence. Failed assertions are displayed as failures.

Every run uses a fresh PostgreSQL database and a separate temporary merchant process. The run captures the merchant's actual records, then removes its own temporary services/data. Your existing login-lab merchant, intents and consents are not reset. Cache expiry uses a one-second TTL in this isolated test app; the normal lab's default remains 30 seconds. Current authorization and ownership checks still precede cache use.

Choose **View mock business** after a run to browse its recorded catalog, orders and returns. The [mock business](http://localhost:8040/mock-business) without a run ID instead shows the persistent local merchant. Catalog search, customer filtering and record inspection are read-only. Scenario snapshots are evidence captured from the independent provider before cleanup, not a second live business system.

Only the latest run is retained in ignored `data/login-lab/scenarios/latest.json` (mode0600), including after a page refresh or service restart. Older run links stop resolving after another run replaces the result. The dashboard shows observed cache and provider counters, with the full journey events under approval/reconciliation evidence.

The dashboard requires a local operator cookie, viewer permission to read and reviewer permission plus CSRF for starting work. Parallel runs, remote Host/client addresses, bearer credentials and arbitrary request fields are refused. The controls are installed only by `gateway.lab:create_app`; they do not exist in the default or hosted production app. The local lab server receives the owner connection through its launcher environment to create/migrate/drop isolated scenario databases; it is never sent to the browser. This extra authority belongs only to the explicit local lab entry point, not the configured production runtime.

Operator login traverses real Keycloak. Automated customer consent steps start from seeded fixture sessions and use the actual delegation endpoints; the dashboard explicitly labels that distinction. Use `/delegate` for the separate manual browser customer-login test. The public catalog test below uses live data, but no website compiler, private business account integration or cloud hosting is added.

## Test a real public company

Open [Scenario lab](http://localhost:8040/lab), sign in as the local operator, and choose **Test Allbirds public catalog**. This independent test retrieves up to five live US storefront results for “runner” through AFI's actual MCP/delegation/cache service. It then sends an equivalent request with a distinct idempotency key and verifies a cached receipt with zero additional website reads. Private-order and return requests must be denied with no source call or write.

This is an **unaffiliated public-data demonstration**, not an Allbirds integration partnership or customer-account connection. The local test identity does not represent an Allbirds customer. Links take you to canonical public product pages. Prices and USD currency are observed from the anonymous storefront; unpublished stock quantity remains null. Results carry their test timestamp and should not be treated as continuously current availability or a checkout quote.

The fixed `allbirds_public` connector permits only public product search. It uses GET `/cart.js` solely to verify anonymous storefront currency and GET `/search/suggest.json` for products, with no credentials, cookies, redirect following or writes. DNS destinations must be public and TLS is pinned to the validated address with hostname verification. Response size and total time are bounded. Live errors are reported as failures; mock data is never substituted.

Each test uses a fresh local PostgreSQL ledger with a 60-second read-cache TTL, captures the public products and receipts, and cleans up its database. Its separate last result lives in ignored `data/login-lab/scenarios/latest-public.json`. The server enforces a 30-second pause between completed live tests. The fictional ten-scenario suite remains separate and does not contact Allbirds. Arbitrary websites, private orders, carts/checkout mutations, purchases and returns are not supported by this public connector.

The source API format follows Shopify's [Predictive Search API](https://shopify.dev/docs/api/ajax/reference/predictive-search). Public website inspection remains a different, read-only evidence tool and does not automatically create this connector for other domains.

## Start

Install Python 3.11+, Docker CLI and a running Docker-compatible engine. Use the same Python environment as AFI:

```bash
python -m pip install -e '.[identity,postgres,mcp]'
python scripts/login_lab.py
```

The default Docker context is `colima-afi-e2e`. On macOS, create this dedicated runtime if it does not exist:

```bash
colima start --profile afi-e2e --cpus 2 --memory 3 --disk 20 --activate=false --ssh-config=false --mount none
```

Alternatively select an existing engine explicitly, for example `python scripts/login_lab.py --context desktop-linux`. The script never switches your active context. Do not point multiple lab instances at the same ports. It starts only containers with its own ownership label.

The first run downloads the official `quay.io/keycloak/keycloak:26.8.2` and `postgres:17` images. It imports [the test realm](../scripts/fixtures/afi-test-realm.json), migrates a dedicated database, provisions trusted account mappings and a registered test agent, and starts AFI plus the merchant in separate Python processes. Container setup can take a few minutes. Logs appear in `data/login-lab/gateway.log` and `provider.log`.

Open [the operator console](http://localhost:8040) and [customer delegation](http://localhost:8040/delegate). Use **localhost**, consistently; the OIDC callback and MCP origin protection are exact.

| Role | Username | Public test password |
| --- | --- | --- |
| Business operator | `operator` | `AFI-operator-test-only!` |
| Customer Alice | `customer` | `AFI-customer-test-only!` |

These credentials are intentionally published fixtures and must never be reused outside this local realm. The operator maps to tenant `maison_demo` with viewer, reviewer and policy-editor permissions. The customer maps to `cus_alice`. Provider email or role claims cannot change those server-side mappings.

## Walk through the complete request

1. Open the operator console and continue with the login provider. Sign in as `operator`. The console should show the fixture merchant and journeys.
2. Open the customer delegation page and sign in as `customer`. The lab forces re-authentication. If Keycloak shows only the previous account's password field, choose **Restart login** (the arrow beside the username) to enter the other username. AFI intentionally refuses an operator subject as a customer unless separately provisioned.
3. Select **Local test assistant**. Grant `orders.track` and `returns.create`, enter `ord_1001` under allowed order IDs, choose an expiry, and confirm the consent. Copy the one-time agent key into a local shell environment; do not put it in a URL, Git commit or shared screenshot.
4. Submit a request through the independent MCP client:

   ```bash
   read -s AFI_AGENT_TOKEN
   export AFI_AGENT_TOKEN
   python examples/clients/mcp_client.py --url http://localhost:8040/mcp/ --scenario return --key lab-return-001
   ```

   Check `python examples/clients/mcp_client.py --help` for current flags. The request should be `pending_approval`; it must not create a merchant return yet. Reusing the same key and payload retrieves the same logical request.

5. In the operator console, find the pending journey and approve its exact plan. The durable worker checks current authority, sends the operation to the separate merchant, and reads back its result. The journey becomes `succeeded` only with a verified receipt. Inspect the request's events, operation and receipt.
6. Return to customer delegation and revoke the grant. Repeat the MCP request with that agent credential. It must fail authorization, even when the original request or a read result was previously cached.
7. Unset the token when finished: `unset AFI_AGENT_TOKEN`.

The fixture merchant permits one return per order. Reusing this lab's persistent data does not reset that rule. Use `orders.track` for repeated read journeys; the original return remains visible for replay and recovery inspection. To test another mutation, use another eligible Alice order and an appropriately scoped new consent. Do not delete only one side's database, which would sever the ledger from its provider state.

## Public website testing

While signed in as the operator, use **Company setup → Public website inspection** with a public HTTPS URL. This makes a bounded public read and reports reachable content plus integration hints. It does not authenticate to that business, bind discovered endpoints as connectors, or authorize actions. The local fixture merchant remains the action target throughout this lab. See [public website testing](public-website-testing.md).

## Services and retained state

| Service | Address / storage |
| --- | --- |
| AFI console, API and MCP | `http://localhost:8040`, `/mcp/` |
| OIDC issuer | `http://localhost:8180/realms/afi-test` |
| Separate fixture merchant | `http://127.0.0.1:8041` |
| Dedicated PostgreSQL | `127.0.0.1:55440`, database `afi_login_lab` |
| Docker containers | `afi-login-lab-keycloak`, `afi-login-lab-postgres` |
| PostgreSQL volume | `afi-login-lab-postgres` |
| Private local state | Ignored `data/login-lab/state.json`, mode `0600` |

Owner/application database passwords and provider keys are generated locally. The application role inherits `afi_app` and runs with the normal ledger constraints; the owner connection is used only by setup to migrate and provision. The public Keycloak client has no client secret. The realm permits only the exact AFI callback with S256 PKCE, disables registration and direct password grants, and uses fixed test subjects.

Restarting the script preserves merchant, ledger and Keycloak state. Setup deliberately reprovisions the trusted mappings, invalidating AFI browser sessions; sign in again. It does not silently erase old consents, intents or provider returns.

Press Ctrl-C in the running script to stop its two Python services. Then stop only its containers with:

```bash
python scripts/login_lab.py stop
```

The containers and volume retain their data. The script provides no destructive reset command. Stop the isolated Colima VM separately with `colima stop --profile afi-e2e` if desired. It does not stop other Colima profiles or Docker engines.

## Production handoff

Keycloak is the selected provider for hosted AFI as well. Use a separate hosted realm and client; the fixture realm is only for this lab.

The lab factory is an explicit Python-only localhost entry point, separate from `gateway.app:app`. Production configuration still requires HTTPS and a reviewed non-mock company profile. The lab's HTTP issuer exception does not relax those checks. Browser cookies retain their Secure/HttpOnly attributes; use a browser that supports the localhost secure-context exception.

For a hosted provider, use [the production identity guide](production-identity.md): register an exact HTTPS callback, configure the issuer and client, provision verified subject-to-business/customer mappings with owner access, and repeat the journey against an authorized merchant sandbox. Public website access alone cannot support a real business mutation.
