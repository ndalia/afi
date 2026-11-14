# Devin work assignments

Use these files as copy-and-paste job briefs for separate Devin sessions. Start each session in `ndalia/afi` from the latest `main`, attach its assigned file and `00-integration-lead.md`, and have it read the repository's `AGENTS.md`. These are future implementation assignments, not claims of completed production features.

## Launch order

| Bot | Assignment | Start condition |
| --- | --- | --- |
| 00 | [Integration lead](00-integration-lead.md) | Start first; agree interfaces and coordinate shared edits |
| 01 | [Commerce connector boundary](01-commerce-boundary.md) | Start now |
| 02 | [Identity and delegated access](02-identity-and-access.md) | Start contract/test work now; provider integration waits for selection |
| 03 | [PostgreSQL ledger](03-postgres-ledger.md) | Start now; coordinate repository methods with 01 and 02 |
| 04 | [Durable execution and reconciliation](04-durable-execution.md) | Design now; integrate after 01 and 03 |
| 05 | [Pilot commerce adapter](05-pilot-commerce-adapter.md) | Provider research now; implementation after 01 and pilot scope selection |
| 06 | [Operator console](06-operator-console.md) | UX/tests now; authenticated integration after 02 and API agreement |
| 07 | [Platform, limits, and observability](07-platform-and-operations.md) | CI/runbooks now; deployment and shared limits after infrastructure selection |
| 08 | [Independent verification](08-verification-and-release.md) | Baseline suite now; continuous integration testing thereafter |
| 09 | [External agent transport](09-agent-transport.md) | Only after an actual client and one protocol are selected |
| 10 | [Model-assisted intake and evaluation](10-model-intake.md) | Only after measured need and core pilot safety gates |

Start 00–03, 06–08 together. Bot 04 can prepare its state/recovery design while dependencies land. Do not start all bots modifying the engine at once. Give each bot a separate clone/worktree and `codex/devin-<number>-<topic>` branch; use small pull requests. Work against merged interfaces, not another bot's uncommitted code.

## Shared execution rules

- Read `README.md`, `docs/prd.md`, `docs/architecture.md`, `docs/roadmap.md`, `docs/next-build-prompt.md`, and `AGENTS.md` before editing.
- Recheck the baseline. The current implementation is a deterministic local demo, with fixed demo identities, SQLite, mock commerce, and manual reconciliation. Never represent these as live production controls.
- Preserve local startup without cloud services. Production configuration must fail closed and cannot fall back to demo credentials or mock commerce.
- Do not invent the merchant, identity provider, cloud host, database vendor, workflow vendor, protocol client, currency, or policy. Record the missing decision and continue independent contract/test work. External sandbox access and writes require a concrete authorized integration task; these briefs alone do not authorize transactions or deployment.
- Own only assigned paths. Request an integration-lead slot before editing shared files. Do not revert other bots' changes. The lead merges compatible PRs in dependency order; bots rebase and rerun affected checks afterward.
- Preserve server-derived authority, tenant isolation, exact approval binding, stable request/operation keys, authoritative verification, and unresolved-write semantics. A new transport or model must use the same service.
- Never log tokens, include real customer data in fixtures, blindly retry uncertain writes, bypass customer constraints, issue refunds, or claim arbitrary external effects are exactly once.
- Run targeted tests and `python -m unittest discover -s tests -v`. API changes also require `python scripts/export_openapi.py`, examples, and status documentation. Add only dependencies the implementation needs.
- Every PR must explain the behavior, migration impact, tests actually run, failure/recovery evidence, and remaining blockers. Label simulated evidence separately from sandbox evidence. Never claim checks that were not run.

## Required handoff from every bot

Provide a PR link, owned files, interface changes, setup instructions, acceptance results, remaining risks, and the next dependency owner. Leave a working local demo. Do not self-merge or deploy unless separately assigned that action.

Human owners must supply the merchant/agent partner, consented cohort, policy approval, provider accounts, pricing/baseline research, operational staffing, and live-pilot launch decision. Coding bots can prepare documents and evidence; they cannot manufacture those approvals or commercial validation.
