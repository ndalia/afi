# Website inspection (bot 11)

**Status:** contract `website-inspection/v1`, published ahead of the implementation so bots 06 and 12 can build
against it. The Pydantic models in `gateway/websites/schemas.py` are the source of truth; `docs/openapi.json`
carries them once the routes land.

## Routes

| Method/path | Permission | Behavior |
| --- | --- | --- |
| `POST /v1/websites` | operator `viewer` (provisional) | Validates the URL, stores a tenant-scoped website record and queues one inspection job. `202` for a new record; `200` when the same URL and descriptor are already registered; `409 website_already_registered` when the URL exists with a different descriptor. |
| `GET /v1/websites/{website_id}` | operator `viewer` | The record, its latest inspection and up to 20 inspection summaries. Another tenant's id is `404 website_not_found`. |
| `POST /v1/websites/{website_id}/inspections` | operator `viewer` (provisional) | Queues a re-inspection, optionally with a different descriptor. |

**Provisional permission choice.** The owner decided: "for now anyone can register a website". Any authenticated operator in the tenant (`viewer`) may register and re-inspect. Agents and unauthenticated callers cannot, and records are always tenant-scoped. Authentication, tenant scoping, the egress/SSRF controls and the per-tenant limits are therefore the main safeguards. Revisit this before onboarding non-demo operators.

Tenant and actor come from the authenticated principal, never from the body. Agents get `403`.

## Request

```json
{"url": "https://shop.example/", "descriptor": {"kind": "openapi", "url": "https://shop.example/openapi.json"}}
```

`descriptor` is optional and must be supplied explicitly by the operator. Descriptors that a page declares
(`<link rel="service-desc">` or `rel="mcp"`) are reported as `declared_unverified` and are never fetched automatically.

## Response states

- `status` (website): `queued` → `inspecting` → one of the inspection results.
- Inspection `state`: `queued` → `running` → `completed`, or `interrupted` if the process stopped or an internal error occurred. Clients poll `GET /v1/websites/{id}` until `state` is terminal; there is no unbounded wait.
- Inspection `result`: `reachable`, `unreachable`, `blocked_destination`, `unsupported_site`, `integration_candidate`. `integration_candidate` means at least one *implemented* adapter matched descriptor evidence. Platform hints alone never produce it.

Every inspection has `public_inspection_only: true`, `private_access: false`, `write_ready: false` and lists `tests_not_performed`.

## What is inspected

- **Website page:** one GET for each hop, with at most 3 redirects. The client sends no credentials or cookies and uses `Accept-Encoding: identity`. The first 64 KiB are parsed. Limits: 5 s per request and 10 s in total. The URL, every DNS answer and every redirect hop are validated. The TCP connection is pinned to a validated IP, and TLS verifies the original hostname. Proxy environment variables are not used. DNS lookups run on daemon threads under a process-wide slot limit of 4, so lookups that outlive their deadline cannot pile up. When no slot is free the result is `dns_unavailable`.
- **Operator-supplied descriptor:** fetched once through the same validated, pinned path with a 1 MiB cap. It must be JSON OpenAPI 3.x. The parser enforces bounds on depth (64), nodes (200,000) and operations (2,000). Only internal `$ref`s are resolved; external ones are counted in `external_refs_ignored` and never followed. Analysis (`gateway/websites/openapi.py`, ported from #46) maps the descriptor onto connector HTTP protocol v1. The analysis is a **proposal only**: `write.status` is always `not_enabled`, no credential reference is named, and the descriptor's `servers` URL is reported as untrusted `declared_base_url`.
- **Page-declared links** (`rel="service-desc"`, `rel="mcp"`) are reported as `declared_unverified` and never fetched.

## Matching against the connector registry (`gateway/websites/catalog.py`)

| Evidence | Candidate | Result |
| --- | --- | --- |
| Descriptor routes in the connector shape, and `http` is a registered connector kind | `http` · `implemented` · `descriptor_match` · `connect_account` | `integration_candidate` |
| Descriptor routes with the right purpose but a different shape | `http` · `partial_descriptor_match` · `configure_custom_api` | `reachable` |
| Shopify generator/CDN hint, or an MCP link | `shopify` / `mcp_server` · `planned` · `hint_only` · `integration_not_supported` | unchanged |

`selected` is always `false`. Bot 12's connection lab selects the adapter and verifies an account. Nothing here connects an account or publishes a capability.

## Egress configurations (`gateway/websites/egress.py`)

| `GATEWAY_WEBSITE_EGRESS` | Allows |
| --- | --- |
| `public` (default) | HTTPS on port 443 to public addresses only |
| `slice_a_fixture` (demo only) | The above, plus the plain-HTTP loopback origins listed in `GATEWAY_WEBSITE_FIXTURE_ORIGINS` (default `http://127.0.0.1:8091`). No other loopback port is allowed, and redirects that leave a listed origin are revalidated under public rules. |

Unknown names, `public` with origins, and non-loopback or non-HTTP origins all stop the gateway at startup. There is no switch that disables validation.

## Limits and persistence

- Per tenant: at most 2 queued or running inspections, and at most 30 inspection requests per rolling hour. Over either limit the response is `429 inspection_limit_reached` with `Retry-After`.
- Two worker threads run inspections.
- An inspection's `duration_ms` is the wall time of the whole job: the page fetch plus any operator-supplied descriptor fetch and analysis.
- Storage is a tenant-scoped repository. In the default demo, `SqliteWebsiteRepository` (`gateway/websites/repository.py`) creates the `websites` and `website_inspections` tables in the gateway's SQLite file. With `GATEWAY_DATABASE_URL`, `PostgresWebsiteRepository` (`gateway/websites/postgres.py`) uses the ledger tables from migration `0008`, under row-level security bound to the actor's tenant. SQLite website records are demo-only and are not copied into PostgreSQL.
- On PostgreSQL the limits hold across gateway processes: each tenant's check runs under a transaction-scoped advisory lock, so two processes cannot both take the last slot. Inspections are ordered by a database sequence assigned under that lock, so an older job that finishes late in any process does not replace a newer request's status. Website identity columns and finished inspections are immutable (triggers), and rolling `0008` back is refused while website records exist.
- Jobs that are queued or running when the process stops are reported `interrupted` and are never resumed silently. On SQLite that happens on the next start. On PostgreSQL another process may still own the job, so each unfinished job carries a 2-minute lease (`lease_expires_at`), set and compared on the database clock. The owning process renews its queued and running jobs every 30 seconds, and the lease restarts when a job begins running, so a job waiting in a busy queue is not reported `interrupted`. Once a lease lapses, the next limit check or read in that tenant reports the job `interrupted` and frees its slot. The website's status changes to `unreachable` only if that job was its newest inspection.

## Walkthrough

```bash
.venv/bin/python -m gateway.websites.walkthrough
```

This starts `python -m gateway.websites.fixture_site` and a gateway with `slice_a_fixture` as separate processes. It then drives the HTTP API through 9 cases: a descriptor match, hints only, a differently shaped API, a metadata redirect, a redirect loop, a non-HTML site, a malformed descriptor, a private literal and an unlisted loopback origin. It exits non-zero if any case fails. To run the pieces manually:

```bash
.venv/bin/python -m gateway.websites.fixture_site --port 8091 &
GATEWAY_WEBSITE_EGRESS=slice_a_fixture .venv/bin/python -m uvicorn gateway.app:app --port 8000 &
curl -s -X POST localhost:8000/v1/websites -H 'Authorization: Bearer demo-operator-key' -H 'Content-Type: application/json' \
  -d '{"url":"http://127.0.0.1:8091/storefront","descriptor":{"kind":"openapi","url":"http://127.0.0.1:8091/openapi.json"}}'
curl -s localhost:8000/v1/websites/<id> -H 'Authorization: Bearer demo-viewer-key'
```

## Console public website test

Open the console and choose **Public website test**. In the default local demo, sign in with
**Use local demo credentials**. The screen uses the authenticated website and knowledge APIs:

1. Enter a public HTTPS URL and inspect it. Inspection evidence, sampled content, errors and
   checks not performed are shown. A private destination test demonstrates the egress refusal.
2. Choose a page on that origin and ingest a preview. The extracted text, hash and freshness
   are available for review. Pages larger than 64 KiB are refused; use a smaller HTML page.
3. Explicitly publish the reviewed revision into the local workspace. This requires
   `knowledge_publisher`; preview content cannot be retrieved before publication.
4. Ask a question as the signed-in customer agent or operator. Retrieval searches published
   workspace knowledge, not just the selected page. Citations show their source URL, revision,
   retrieval time and expiry. Repeat the exact request to test the cache; the UI displays the
   server's `X-AFI-Knowledge-Cache` response header (`hit` or `miss`), never infers a hit from
   equal text. Cache entries are process-local and may expire between requests.

Test history stays in the tab; website and source records remain persisted in the workspace.
Re-ingesting the same page in the tab creates a new preview; publication checks the currently
published revision. The page contains retrieved passages rather than a generated answer.
This flow performs anonymous public GETs only. It does not connect private business accounts,
publish commerce capabilities, or change the mock commerce playground into a live integration.

### Run all tests

Enter a public page URL and choose **Run all tests**. This runs inspection, ingestion,
temporary publication, citation retrieval, a measured repeated-query cache check, private-address
refusal, no-evidence retrieval, and temporary-source cleanup. The button requires the knowledge
publisher permission. If an agent credential is available, retrieval uses it; otherwise it uses
the signed-in operator, and the result states the audience.

The run uses Question if supplied, otherwise chooses a query from the fetched page. Use a small
HTML page such as `https://basecamp.com/reliable`; a large homepage may fail ingestion. Dependent
checks are marked skipped after a failure; the independent refusal checks still run. Each row
reports passed, failed or skipped, with a final count. Only a citation for this run's revision
passes the citation check; unrelated workspace results do not count.

Clicking the button explicitly authorizes temporary local publication for the test. Cleanup
revokes that source (including after failed ingestion), removes its preview, and invalidates
its knowledge cache. Displayed citations remain historical run evidence. If cleanup cannot be
confirmed, the run reports failure and offers **Retry test cleanup**; do that before another
run. A closed tab or stopped server can interrupt cleanup, so unfinished test sources should
be reviewed before treating the local workspace as curated knowledge. No external writes or
private business access are enabled by the run.

Manual ingestion remembers sources by website and normalized page URL and refreshes the matching
source after reinspection instead of creating another published copy. Automated runs always
create a separate temporary source, so cleanup cannot revoke an existing curated source. An
origin-changing public redirect triggers registration and inspection of the final URL before
ingestion (at most two origin changes); the same-origin and egress checks remain in place.

When you change URLs, an automatically generated question is regenerated from the new page;
a question you typed is preserved as an explicit override. History labels include the tested URL.
A completed inspection or recorded ingestion that fails with `inspection_timeout`, `dns_unavailable`
or `website_unreachable` receives at most one read retry. Ingestion retry refreshes the same
temporary source so cleanup still revokes the entire test source. HTTP errors, TLS verification
failures, blocked destinations and size failures are not retried. A non-2xx page response fails
the inspection check even when the host itself was reachable. Limits are never relaxed.

Automatic test retrieval is scoped to the run's temporary source (`source_id`); unrelated
workspace content cannot satisfy or crowd out its citation check. Manual retrieval retains
workspace-wide search. Live multi-company results and remaining site limits are recorded in
[public website verification](public-website-verification.md).

### Automatic linked-page fallback

After `page_too_large`, Run all tests requests `/v1/knowledge/page-candidates` as the authenticated
knowledge publisher. The service validates tenant ownership and same-origin URL, fetches one
HTML sample capped at 1 MiB through the existing pinned transport, and proposes at most eight
actual anchor links. External origins, credentials, query-bearing links, common account/action
paths and unsupported file links are excluded. It never executes scripts or recursively crawls.

The console tries at most three candidates, using the explicit `html_budget: linked_page` request
mode (1 MiB); normal ingestion remains `standard` (64 KiB). Both modes retain the same public
egress, TLS, redirect and 20,000-character extraction bounds. Failed test sources are revoked
before replacement; the final source is revoked by normal test cleanup. The selected fallback
budget is remembered in the tab for a subsequent manual preview/publication. Attempts and limits
are visible, and exhaustion remains a failure. See [the onboarding guide](getting-started.md).

Manual source reuse now uses a server-side filter on website, normalized page URL, audience
and category before the listing limit. Older sources are not hidden by newer revoked test rows,
and operator-only or other-category material is not silently overwritten. If multiple intended
customer/company-profile sources match, the console asks which one to refresh. Automatic queries
use indexed body text rather than title-only words. Link discovery honors the first HTML base
URL, while retaining same-origin filtering even when the base points elsewhere.
