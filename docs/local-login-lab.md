# Local login and delegation lab

This lab runs a real Keycloak OIDC authorization-code flow with PKCE, PostgreSQL-backed AFI sessions and customer delegation, the governed MCP interface, and a separate HTTP fixture merchant. It provides a repeatable end-to-end test without signing up for a hosted identity service or connecting a real merchant account.

All accounts, customer orders and merchant writes here are test fixtures. This is an isolated localhost setup. It does not configure a production identity provider, purchase anything, issue a refund, or connect private systems belonging to a public website.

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
