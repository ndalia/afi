# Bot 06 — Website onboarding, integrations console, and operator workflows

Build the operator-facing product that lets a business enter a website, understand what can be connected, connect an account, test capabilities, and inspect actual execution. Follow `docs/devin/README.md` and the product contract in `docs/website-integrations.md`. These are implementation requirements; the current console is still a local commerce demo.

## Ownership and collaboration

Own `gateway/static/`, `tests/ui/`, and `docs/operator-guide.md`. Preserve existing local workflows. Do not create a separate authorization or execution path, move credentials into browser storage, or rewrite the frontend stack without an agreed need.

- Bot 11 supplies website-inspection jobs, detection evidence, and connection candidates.
- Bots 01/05 supply connector metadata, supported capabilities, provider permissions, and authoritative readback.
- Bot 02 supplies operator sessions, delegated identity, connection authorization, and role rules.
- Bot 12 supplies connection-test plans/runs, structured diagnostics, and reports.
- Bot 04 supplies durable execution, pending verification, reconciliation, and recovery state.
- Bot 00 owns shared API/schema changes; agree request/response examples before wiring screens. Bot 07 supplies telemetry and health facts. Bot 08 independently verifies the complete journey.

Build against explicit fixture responses while contracts land, then replace them with the real APIs. Fixture mode must be visibly labeled and cannot silently handle a failed real connection.

## Required screens and behavior

### 1. Websites: inspect a URL

Add a Websites entry to navigation with a list of tenant-owned sites and an Add website flow. The form accepts an HTTPS website URL and explains that inspection checks public connection evidence; it does not grant private account access.

Show a queued/running/completed/failed inspection and a bounded progress timeline. The result must include the normalized site URL, inspection timestamp, inspected public pages, candidate platform/integrations, evidence source, confidence or evidence strength, and the next supported connection step. Render inspected content as untrusted text.

Distinguish these outcomes in plain language:

| Result | What the operator sees | Next action |
| --- | --- | --- |
| Supported provider detected | Evidence and the reviewed connector that can be installed | Connect account |
| OpenAPI or MCP endpoint supplied/detected | Endpoint identity and what still needs review/authentication | Review integration |
| Website reachable, no supported integration | Reachable website; no executable connector established | Supply API documentation or request a connector |
| Website inaccessible or inspection blocked | Safe diagnostic with the failed stage | Correct URL or retry permitted inspection |
| Account connection required | Public detection completed; private access absent | Complete provider authorization |

Never show Connected because the homepage returned HTTP 200, a platform logo was detected, or an endpoint description exists.

### 2. Integrations: connect, inspect, and manage accounts

Show connector cards with supported outcomes, connection method, requested permissions, read/write classification, and supported environments. The first actionable cards must match implemented adapters, not a large catalog of unimplemented logos.

The Connect flow must bind the selected website, tenant, provider account/store identity, and environment. Use the provider authorization flow or the approved server-side secret-entry method from Bot 02. Do not put provider credentials in URL parameters, localStorage, sessionStorage, downloaded reports, screenshots, or analytics. For OAuth, show cancellation, denied scopes, expired setup, wrong account, and successful return states.

The connection details page must show account identity, configured versus granted scopes, capabilities that are enabled/blocked, last check time, last successful read, verifier readiness, pending unresolved operations, and a redacted health timeline. Keep connection/authentication status separate from capability readiness: a valid token can still lack return-creation scope or an authoritative verifier.

Provide permission-aware actions: Test connection, Reauthorize, Disable new writes, Disconnect, and View test reports. Explain the impact of disconnect/disable on new work and existing unresolved work using backend state. Never imply that disconnecting rolls back a completed provider operation.

### 3. Connection Lab: test whether the integration works

Expose Bot 12's test runner from the website and connection details pages. Require the operator to choose the target connection, environment, capability, authorized test resource, and mode.

| Mode | UI behavior | Evidence shown |
| --- | --- | --- |
| Inspect | Public website/integration discovery only | Reachability and discovery evidence |
| Read | Execute a permitted provider read | Account/resource mapping, filtered result, timestamp/source |
| Dry run | Validate authority, inputs, policy, current facts, and plan without mutation | Exact plan, expected effect, constraints, approval requirement, zero-write confirmation |
| Write and verify | Create a normal gateway intent and follow its approval/execution lifecycle | Operation identity, provider reference, authoritative readback, receipt or unresolved state |

A write test must identify the exact action, affected resource, fee/currency, selected sandbox/live environment, approval requirement, and whether a reversible cleanup action exists. Do not call the mode harmless or pretend dry-run success proves the provider can write. Sandbox writes must use authorized test records. Live writes require the normal explicit authority and operator flow; this screen cannot bypass them.

Show individual stages and durations: URL/DNS/TLS reachability where applicable, account authentication, scope check, resource ownership, schema/input validation, policy, plan, dispatch, verification. A failed stage must have a stable reason, safe explanation, and permitted next step. Support canceling queued test work without claiming already-dispatched writes are canceled.

For transport loss after submission, retain the submitted payload/key and show an uncertain submission state. Recover the existing run/intent with the same identity; do not automatically create a replacement. Let operators compare test runs and download redacted machine-readable and readable reports.

### 4. Journeys, approvals, and policies

Keep the existing journey inspection and extend it with website/connection/environment, connector/capability version, resource ownership evidence, exact plan/hash/expiry, fee/currency, approval actor, dispatch attempts, and verification evidence. Use server pagination and filters for connection, capability, status, and unresolved age.

Approval actions must display the current bound plan and disable while in flight. Stale plans, changed policy, revoked delegation, and expired sessions must produce an explicit current state. An operator cannot raise the customer's fee ceiling or press a generic retry on an ambiguous write.

Keep reconciliation as a distinct action with its evidence and next attempt/escalation state. Policy editing uses expected revisions and never silently overwrites concurrent publication. Show role-restricted controls using authenticated server context; hiding a button does not replace server authorization.

## Implementation sequence

1. Agree contracts with 00/11/12 and add labeled UI fixtures for each required state.
2. Deliver website list/inspection and integration connection details with actual backend data.
3. Deliver Connection Lab inspect/read/dry-run flows and downloadable redacted reports.
4. Integrate authorized sandbox write-and-verify, approvals, and unresolved recovery.
5. Add browser tests and operator walkthrough; remove fixture substitutes from real-mode flows.

## Acceptance evidence

- A fresh operator can enter a controlled website URL, inspect evidence, connect the intended test account, run an authorized read, plan an action, approve it, and view authoritative verification without editing a database.
- A reachable unsupported website stays unsupported; insufficient scopes stay blocked; wrong-account OAuth cannot attach another tenant's store.
- Browser tests cover no-data states, API failures, expired sessions, role restrictions, malicious inspected text, stale decisions, double-clicks, network loss, and uncertain writes.
- Keyboard navigation, dialog focus, accessible labels/status announcements, and narrow-screen layouts work through the entire journey.
- Screenshots and report examples show environment labels and actual recorded state. No simulated receipt is described as live fulfillment.

Deliver the UI PR, operator guide, screen/state inventory, API dependencies, browser-test results, screenshots, and one end-to-end connection report. Record unavailable integration credentials as a sandbox-test gap while still finishing fixture-backed UI and contract tests.

## Company-agent knowledge, routing, and optimization views

The website connection workflow is part of the six-pillar company agent described in `docs/company-agent-platform.md`. Add these product behaviors with Bots 13–16; static feature cards do not satisfy them:

- **Knowledge workspace (Bot 13):** register approved website/document sources, preview extracted content and audience, inspect provenance/revision/freshness, refresh or revoke a source, and review policy drafts separately from informational content. Show which published sources a journey used. Imported prose never publishes executable policy itself.
- **Agent journey (Bot 14/07):** show inbound MCP/client identity and delegated customer, requested outcome, clarification revisions, selected typed capabilities/steps, cited sources, exact policy/approval, provider/account route, partial effects, and verified result or next step. Show concise decision summaries and evidence, never private model chain-of-thought.
- **Cache and routes (Bot 15):** show authorized cache hit/miss/stale rejection and source age, registered eligible routes, selected route/version/reason, and disabled/ineligible route reasons. Route edits require the appropriate role/version checks. A pending mutation cannot be moved to a different provider from this UI.
- **Optimization review (Bot 16):** list trace-backed proposals with owner, affected version/capability, expected benefit, evidence cohort, safety/cost impact, held-out evaluation, rollout scope, and rollback condition. Separate draft, evaluated, approved, published, rejected, and rolled-back states. Reviewer approval publishes a new controlled version; proposals cannot raise customer limits or autonomously grant access.

Acceptance adds an independent MCP-initiated journey visible in the console, an informational answer with source citations and stale-source handling, a reviewed knowledge/policy change, a traceable authorized cache/route decision, and an evaluated optimization proposal with authorized publication and rollback. UI tests must cover insufficient reviewer permission, concurrent version conflicts, revoked sources, missing evaluations, and in-flight work pinned to its original approved versions.
