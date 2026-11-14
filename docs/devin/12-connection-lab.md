# Bot 12 — Connection management and executable integration lab

## Mission

Build the service that lets an operator connect a website integration, test what it can access, and run a real capability through planning, execution, verification, and a useful report. Follow `docs/devin/README.md`, `website-integrations.md`, and `company-agent-platform.md`. You are not alone; do not revert other bots' work.

## Ownership and dependencies

Own `gateway/connections/`, `gateway/lab/`, `tests/connections/`, `tests/lab/`, and `docs/connection-lab.md`. Bot 01 owns adapters;02 owns credential/auth flows;03 storage;04 execution;05 provider-specific logic;06 screens;11 website evidence. Bot 00 coordinates shared files. Publish lifecycle, check-result, capability-readiness, lab-run, and report contracts before UI integration.

## Connection implementation

1. Create a tenant-owned draft bound to website, implemented adapter/version, and explicit fixture/sandbox/live environment.
2. Use bot 02's supported authorization/secret-reference contract. Store verified provider account/scopes, never tokens in API responses, browser storage, logs, or exported reports.
3. Implement connection tests as separate non-mutating checks: network reachability, authentication, account match, scopes, schema compatibility, authorized sample read, and verifier availability. Identify exactly which capabilities are ready and why others are disabled.
4. Persist current revision, test timestamps, state, capability bindings, and degraded/reconnect/disconnect behavior. Reconnecting a different account cannot silently replace an existing operation's destination.
5. Support reviewed operation mapping/publication with bot 01. A successful credentials check does not enable every imported API operation. Changes require expected revision and invalidate incompatible plans through bot 04.
6. Implement disconnect/disable while retaining ledgers, receipts, and unresolved cases. Show whether verification is still possible after credential revocation.

## Lab implementation

- Provide inspect, read, preview, execute-and-verify modes. A normal connection test must never perform a hidden mutation.
- Read/preview modes use the same typed input, ownership, policy, and constraints service as the company agent. Preview produces no write and does not imply subsequent approval.
- Execute delegates to existing intents/approvals/operations; do not build a second authorization or mutation path. Customer authority and operator approval remain distinct.
- Persist lab run identity, selected connection/account/environment/revisions, actor, mode, bounded inputs, linked journey/operation, safe results, check timeline, evidence, and uncertainty. Replays retain logical keys.
- Return polling/report contracts for asynchronous checks. API timeout must not convert an accepted write to failed or invite a new-key retry.
- Include presets for authorization/scope failures, forbidden order, missing fields, fee denial, stale policy, successful read, approved write, throttling, malformed output, commit-then-timeout, and unavailable verification. Inject failures only in controlled fixtures.
- Export a redacted report with passed/failed/skipped checks, evidence level, provider effects observed, authoritative verification references, unmeasured items, and next steps.

## Demonstration and acceptance

Provide one launcher and exact example sequence: register fixture website → inspect → connect fixture account → pass read checks → publish reviewed capability → read → preview with zero effects → approve one action → verify separate provider state → replay with no additional effect → export report.

Repeat with bot 05's actual authorized sandbox when configured, clearly labeling fixture versus sandbox evidence. Demonstrate invalid/expired credentials, read-only scopes, wrong account, cross-tenant connection IDs, stale binding revision, and no-supported-verifier behavior. None may silently fall back to fixtures or enable writes.

Run bot 08's independent effect-counting suite. Include setup and missing-secret instructions so credentials being absent block sandbox verification only, not local executable functionality. Do not deploy or perform live transactions as part of this brief.
