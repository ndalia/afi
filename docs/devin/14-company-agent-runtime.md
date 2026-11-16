# Bot 14 — Company agent and intent orchestration

## Mission

Build the company-side agent behind the inbound agent protocol (MCP or A2A, not yet chosen), rather than stopping at a collection of tools. It understands a business outcome, consults scoped company knowledge, proposes a typed plan, coordinates authorized execution, and returns verified results or a clear next step. Read `docs/company-agent-platform.md`, `docs/website-integrations.md`, and shared Devin rules.

## Ownership and dependencies

Own `gateway/agent/`, `tests/agent/`, and `docs/company-agent-runtime.md`. Bot 10 owns model planning;13 knowledge;09 MCP;01 capability/connector definitions;02 identity;04 durable execution;15 cache/routing;07 traces. Coordinate shared engine/app/models and lifecycle changes through bot 00. You are not alone; preserve other work.

## Build tasks

1. Define a company-agent service accepting authenticated context, stable request identity, structured/natural-language outcome, hard constraints, and optional clarification revision. MCP and HTTP must call this same service.
2. Implement supported-capability discovery and planning context from reviewed bindings, current authority, knowledge revisions, policy, and execution budgets. Do not expose integration secrets to the planner.
3. Define a typed bounded plan/step graph: capability/version, connection/binding/account, inputs, dependencies, constraints, preconditions, verifier, approval requirement, and expiry. Validate every planner output against the registered contract.
4. Implement a deterministic planner fixture plus10's optional configured model planner. The runtime must remain fully testable without model credentials.
5. Persist plan/interaction revisions and clear states for required input, planning, approval wait, queued/running, verification, completed/denied/failed/partial. Agree compatible API changes with bot 00/09/06; do not reinterpret old records silently.
6. Ask for specific missing fields and support revision-aware continuation. Recheck authority and invalidate prior plans/approvals when executable meaning changes. A conversation reference is not a credential.
7. Dispatch only through bot 04's service. Revalidate at execution; handle operator waits, provider faults, and verification asynchronously. An agent may decide to wait/escalate; it cannot mark an unverified mutation successful.
8. Support a bounded multi-step fixture workflow, such as retrieve own order → evaluate return → plan return → approval → create → verify. Stop dependent steps on uncertainty. Compensation is a distinct reviewed action; do not invent rollback for external effects.
9. Return structured next actions, citations, result/evidence references, and versioned receipts. Include partial effects explicitly. Record safe planning decisions and budget usage with bot 07, not hidden model reasoning.
10. Enforce limits on steps, elapsed time, model/provider calls, and authorized cost. Cancellation stops future dispatch where possible without claiming to reverse committed work.

## End-to-end acceptance

An independent MCP client submits an outcome, receives missing-field clarification when needed, obtains a bounded plan, waits for operator approval, and receives a provider-backed verified result. Demonstrate knowledge citation, unsupported request refusal, injected content, changed constraints, revoked grant, expired approval, stale connection mapping, and commit-then-timeout recovery.

A model that outputs an unregistered operation, arbitrary endpoint, forged approval, higher fee, or different customer is rejected before dispatch. A duplicate request or repeated continuation cannot repeat the effect. Show the complete journey in06 and bot 07 and prove effects using08's independent provider checks.

Deliver runtime/planner contracts, persisted-state design, runnable fixtures/client walkthrough, and recovery evidence. No actual model provider or merchant credentials may be invented; configured integrations have explicit missing-config states.
