# Devin assignments — company agent, MCP, and connected business systems

Build the company-agent product described in [Company agent platform](../company-agent-platform.md) and [Website integrations and test lab](../website-integrations.md). These are required reading for every bot. The existing code is a local starter, not evidence that the target platform is implemented.

The product must support: **website URL → integration discovery → authenticated account connection → capability publication → MCP request → company-agent plan → authorized execution → authoritative verification → observable result → evaluated improvement**.

## Where the bots run

- **Software Factory** is the Devin bot that runs this plan. Its [conversation](https://app.devin.ai/sessions/4647616879e146598506d203ac98168a) is the integration lead and starts the session for each brief.
- **Teams:** discuss afi with the bot and the owners in the [#AFI-AMB channel](https://teams.microsoft.com/l/channel/19%3A93f44bcc221840bf9ca7ec5a3b00def8%40thread.tacv2/AFI-AMB?groupId=fde8aaa3-cd9b-4dcc-990e-649548b4d52a&tenantId=3738c979-7be6-4579-8870-ad081e4121e5) (Ambassadors team).

## How to assign a bot

Give each Devin session this index, its individual brief, `AGENTS.md`, and the two product specifications above. Start from latest `main` on a separate clone/worktree and `codex/devin-<number>-<topic>` branch. Ask it to deliver a small working vertical slice with an executable walkthrough, tests, evidence, and a PR. Files, diagrams, and placeholder integration cards alone are not completion.

## Roles and dependencies

| Bot | Job | Concrete deliverable | Dependencies |
| --- | --- | --- | --- |
| 00 | [Integration lead](00-integration-lead.md) | Agreed contracts, coordinated PRs, complete URL-to-MCP-to-action walkthrough | Start first |
| 01 | [Connector framework](01-commerce-boundary.md) | Executable direct/OpenAPI/MCP/workflow ports, reviewed mappings, independent provider fixtures | Contracts with 00/03/12 |
| 02 | [Identity and trust](02-identity-and-access.md) | Customer delegation, operator roles, account authorization/session/secret contracts | Local contracts now; actual IdP when selected |
| 03 | [Persistent ledger](03-postgres-ledger.md) | Tenant-scoped Postgres migrations/repositories and transactional outbox | Contracts with 00/02/04/12/13/14 |
| 04 | [Execution and recovery](04-durable-execution.md) | Durable plans/steps, dispatch, authoritative verification, reconciliation | 01/03 interfaces; coordinate 14 |
| 05 | [Provider integrations](05-pilot-commerce-adapter.md) | One real sandbox commerce path; reviewed CRM/ERP/workflow contracts and executable fixtures | 01/02/12; real account for provider evidence |
| 06 | [Operator product](06-operator-console.md) | Website onboarding, connections, lab, agent journeys, knowledge/review/reporting screens | Fixture contracts now; backend APIs as they land |
| 07 | [Observability and operations](07-platform-and-operations.md) | Cross-MCP/agent/provider traces, outcome/cost reporting, limits, CI/runbooks | Event contracts early; platform later |
| 08 | [Independent verification](08-verification-and-release.md) | Controlled websites, independent effect counts, full acceptance matrix and evidence | Starts now; validates every slice |
| 09 | [MCP company interface](09-agent-transport.md) | Required working MCP server and independent external-agent client | 00/02/14 contracts; fixture service first |
| 10 | [Intent interpretation/planning](10-model-intake.md) | Typed planner, clarification, grounded model adapter, adversarial evals | 13/14 contracts; deterministic fixture first |
| 11 | [Website discovery](11-website-discovery.md) | URL inspection, bounded evidence, integration suggestions and next steps | 01 registry, 12 connection contract |
| 12 | [Connections and test lab](12-connection-lab.md) | Account tests, readiness, read/preview/execute modes and redacted reports | 01/02/04/11; local fixture first |
| 13 | [Business knowledge](13-business-knowledge.md) | Scoped website/document ingestion, policies, objectives, source citations | 11 fetching, 02 access, 03 records |
| 14 | [Company agent runtime](14-company-agent-runtime.md) | Bounded planning/orchestration, clarification revisions, waits, results | 01/02/04/10/13; fixture interfaces first |
| 15 | [Caching and routing](15-caching-and-routing.md) | Authorized fresh read reuse, equivalent-route selection and measurements | 01/02/04/13/14 |
| 16 | [Optimization](16-optimization.md) | Evidence → proposal → holdout evaluation → approval → rollout/rollback | 07/08/10/13/14/15 |

These are workstreams, not a requirement to pay for 17 concurrent sessions. With limited slots, start 00/01/11/12 to land the website connection slice, then 09/13/14/10 for the company-agent/MCP slice, while reusing 06/08 for product/verification. Start 02/03/04/07 early for production foundations without making a cloud rollout a prerequisite for local integration evidence. Add 15/16 once there are real traces to evaluate. No bot independently edits shared engine files in parallel.

## Deliver integrated slices

### Slice A — A website can connect and do something

Use an independently running fixture website/API. Enter URL, inspect evidence, select an implemented adapter, connect a test account, run checks, publish a reviewed capability, perform a read, preview a write with zero effects, approve/execute, verify provider state, replay without another effect, export report. Bots 01/11/12/06 own delivery; 08 verifies. Credentials for a real merchant are not needed for this slice.

### Slice B — A company agent works behind an inbound agent protocol (MCP or A2A, not yet chosen)

An independent MCP client discovers company capabilities, asks for an outcome, receives grounded knowledge/clarification, submits a completed request, waits for approval/execution, and retrieves a verified receipt. Bots 09/10/13/14 integrate with the same execution service. Show the whole journey, not separate disconnected demos.

### Slice C — Real provider sandbox and production foundations

Repeat A/B against one actually authorized provider test account; demonstrate account/customer isolation, approved effect/readback, expired credentials, throttling, and response-loss reconciliation. Add Postgres, durable workers, shared limits and operational evidence. Missing credentials block provider-specific verification only; they must not cause silent mock fallback or halt independent local delivery.

### Slice D — Measurable fulfillment improvements

Measure authorized cache reuse and reviewed read routing. Turn a recurring trace-backed problem into a proposal, evaluate baseline/candidate on held-out cases, obtain review, publish a scoped revision, and demonstrate rollback. No autonomous permission or customer-budget changes.

## Shared contracts and change rules

Bot 00 coordinates auth context, capability definitions, connection/binding versions, knowledge sources, typed plans, lifecycle states, events, receipts, and lab reports. Each owner proposes schemas, errors, sample requests/responses, versioning/migration impact, and tests before another bot integrates. Shared files include `gateway/app.py`, `engine.py`, `models.py`, `config.py`, package/dependency files, generated OpenAPI, and top-level docs. Assign exclusive edit windows or have 00 integrate their focused patches.

Bots own their listed modules/tests, preserve others' changes, and rebase on merged contracts. API proposals in the specs are targets for agreement, not claims of implemented endpoints. Do not maintain competing auth/execution engines behind MCP, lab, or console paths.

Run targeted checks and `python -m unittest discover -s tests -v`. API changes require `python scripts/export_openapi.py`, examples and implementation-status updates. Use actual independent HTTP/provider/process tests for claims about connectivity, side effects, or crash recovery.

## Trust and deployment boundaries

Derive authority server-side. Recheck scope/ownership before cache and execution. Bind approvals to exact plans/account/constraints/versions/expiry. Persist stable operation identities before writes. Verify postconditions; never blindly retry or fail over unresolved mutations. Treat all website, schema, tool, and model content as untrusted. Protect egress and credentials. Keep fixtures, sandbox, and live evidence visibly separate.

Keep the default demo cloud/model-free and production fail-closed. These are implementation briefs, not authorization to deploy, move money, create live customer transactions, crawl arbitrary sites, or wire credentials. The human owner supplies actual accounts, provider/IdP selections, permitted resources/actions, customer consent, budgets, policy, and launch authorization. Build controlled fixtures and useful contracts while those decisions are pending.

## Required PR handoff

Every bot supplies: behavior delivered; owned files; API/schema changes; exact install/run/demo commands; test resource IDs and configuration without secrets; tests run with results; independent evidence for effects; failed/unrun cases; known limits; and next owner/dependency. Do not self-merge/deploy unless explicitly assigned. Bot 08 maintains the acceptance matrix; bot 00 maintains the integrated status and rollout gates.
