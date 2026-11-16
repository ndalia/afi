# Next build brief — company agent, MCP, and website integrations

Build the target in `company-agent-platform.md` and `website-integrations.md`, using the ownership and dependency plan in `devin/README.md`. Read `AGENTS.md`, the PRD scope update, architecture, and current verification evidence before editing. Reuse the existing deterministic gateway rather than replacing its authorization/execution boundary.

## Required outcome

A company connects its website and supported business integrations, publishes reviewed capabilities, and runs a company agent behind the inbound agent protocol (MCP or A2A, not yet chosen). External agents submit outcomes with identity and constraints; the company agent uses scoped knowledge to form a typed plan and coordinates authorized verified operations. Operators can test connections/actions and inspect complete journeys. Caching/routing and optimization improve measured fulfillment under reviewed rules.

## First integrated slice

Ship an independently running fixture website/API and a product walkthrough: enter URL → bounded public inspection → select implemented integration → connect account → non-mutating account/scope/schema/read checks → publish selected capability → authorized read → write preview with zero effect → exact approval → operation persistence → provider write → authoritative verification → receipt → replay without another effect → redacted report.

This local integration slice must work without real merchant credentials. Include page-only unsupported sites, wrong credentials/account, missing scopes, forbidden customer, malformed output, redirect-to-private-address, provider throttling and committed-write response loss. Discovery must never imply account authorization or write readiness.

## Company-agent slice

An independent MCP client discovers permitted capabilities, requests a business outcome, receives grounded knowledge/clarification, and follows a typed plan through approval/execution/verification. Both MCP and REST use the same application service. The runtime persists interaction/plan revisions and handles waits, budgets, uncertainty, and partial effects. A deterministic planner fixture keeps local runs free of paid model dependencies; configure actual model-assisted planning with explicit provider access when available.

Implement knowledge ingestion/review/citations, structured policy publication, safe read caching, deterministic equivalent-route selection, cross-surface observability, and a reproducible optimization proposal/evaluation/review/rollout/rollback example. Refer to the six-pillar acceptance table in the company-agent specification.

## Real integration and production gates

Implement one selected provider adapter with pinned official API/SDK versions and a documented operation contract. Repeat the flow against an actual authorized test account with independent readback; fixture tests cannot establish real support. Do not substitute refunds for return creation.

Add production identity/delegation/operator auth, Postgres migrations, durable outbox/workers and reconciliation, shared limits, secrets, TLS, backups/restore and alert ownership. Missing real accounts block their verification only; continue useful fixture and contract implementation. No mock fallback in pilot mode, arbitrary API proxy, blind uncertain-write retry, or parallel lab/MCP bypass.

## Definition of done

Deliver exact install/run/client commands, sample configuration without secrets, named fixture resources, current examples/OpenAPI, tests, redacted reports, and an acceptance matrix mapping each requirement to actual implementation/evidence. Distinguish fixture, provider sandbox, configured model, and unverified production results. Show independent effect counts and crash recovery. Leave unresolved outcomes visible and owned.

Bots open focused PRs and coordinate shared files through bot00. The human owner supplies actual provider accounts, customer consent, policy, budgets and launch authorization. This engineering brief does not authorize live transactions or deployment.
