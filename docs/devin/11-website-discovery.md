# Bot 11 — Website onboarding and integration discovery

## Mission

Build the first step of the usable company-agent product: enter a business website URL and receive a concrete, evidence-backed integration report and next connection step. Read `docs/devin/README.md`, `docs/website-integrations.md`, and `docs/company-agent-platform.md` before editing. You are not alone; preserve other bots' work.

## Ownership and dependencies

Own `gateway/websites/`, `tests/websites/`, and `docs/website-inspection.md`. Bot 01 owns adapter definitions; bot 02 identity; bot 03 storage; bot 06 UI; bot 12 the connection lab. Coordinate shared app/models/config/engine and dependency edits with bot 00. Publish inspection schemas early so06/12 can build against fixtures.

## Build tasks

1. Register a website under authenticated tenant/operator context. Normalize its submitted URL and public origin; maintain inspection time, state, bounded evidence, and safe failure reasons.
2. Implement a bounded public HTTP inspector. Show reachability, final origin, available metadata, declared integration references, and supported platform hints with provenance. Unknown is valid; do not fabricate an API because a site looks like a known provider.
3. Accept explicitly operator-supplied OpenAPI/MCP descriptors through reviewed validation. Discover candidate operations, never automatically authorize/publish them. Descriptions and source content are untrusted.
4. Match evidence to bot 01's implemented integration registry. Return suggested adapter, evidence/confidence, required account connection, supported capabilities, missing requirements, and an action such as connect account or configure custom API.
5. Implement destination and parser controls from the website specification: validate DNS/destination and each redirect, block private/internal/metadata addresses, bound time/bytes/redirects/reference expansion, reject embedded credentials and unsupported schemes. Use controlled egress, not arbitrary server-side fetch.
6. Persist/report inspection jobs with limits and stable IDs. A timeout or failed site must produce an actionable report, not a permanent loading spinner. Inspection cannot mutate the site or use customer credentials.
7. Supply a repeatable fixture website set with bot 01/08: supported storefront hints, valid OpenAPI API, page-only marketing site, misleading integration hints, redirect loop, oversized response, malformed descriptor, and blocked destination. Fixtures must be independently reachable HTTP services.
8. Let an operator associate an inspected website with a verified provider connection. Branding/HTML evidence cannot replace provider account verification or prove customer authority.

## Proposed contracts and artifacts

Implement agreed versions of website registration/read endpoints in `website-integrations.md`. A report includes `website_id`, origin, status/time, observations with source/check/outcome, integration candidates, tests not performed, safe error, and next actions. Do not include fetched secrets or arbitrary full HTML in logs.

Deliver a fixture launcher, sample requests, expected reports, schemas, UI handoff fixtures, and a document explaining which checks were actually performed.

## Acceptance

- An operator enters a fixture URL and obtains a deterministic candidate integration and account-connection step.
- A plain website is reachable but has no executable capability until a supported authenticated integration is configured.
- False platform hints do not verify account control or grant access.
- Redirect/DNS/private-address cases are rejected before forbidden egress; an integration descriptor cannot escape those controls.
- Cross-tenant report reads fail; repeated inspections are bounded and traceable; failures are safe and explicit.
- Tests exercise actual controlled HTTP fixtures, not only mocked HTTP responses.

No live credential collection, account creation, port scanning, scraping unbounded sites, or arbitrary browser actions. Finish runnable local discovery even if a real merchant has not been selected.
