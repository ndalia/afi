# Bot 10 — Intent interpretation, typed planning, and model evaluation

## Mission

Implement the intent-understanding component used by bot 14's company agent behind the inbound agent protocol (MCP or A2A, not yet chosen). This is a core product workstream; a paid model is optional for the local path. Read `docs/company-agent-platform.md` and shared Devin rules. You are not alone in the repo.

## Ownership and dependencies

Own `gateway/intake/`, `evals/intake/`, and `docs/intake-evaluation.md`. Bot 14 owns runtime/state/dispatch;13 knowledge;01 capabilities;02 authority;09 MCP;08 independent evaluation;16 optimization. Coordinate shared input models/config/dependencies with bot 00. Do not create a second agent orchestrator.

## Build tasks

1. Define a planner input with authenticated permitted capability set, bounded user outcome/structured input, hard constraints, scoped knowledge and source revisions, and execution budgets. Identity and approvals are never inferred from text.
2. Produce a typed proposal: selected registered capability or bounded plan, validated fields, preserved constraints, cited knowledge, missing fields/conflicts, unsupported reason, and safe decision summary. Runtime14 independently validates it.
3. Supply a deterministic planner/recorded-provider fixture for fully runnable local tests. Implement a configurable model-provider adapter using the selected supported API when authorized; do not invent credentials or require a paid model for default startup.
4. Handle natural-language supported requests, missing order/reason, ambiguous products, conflicting fee/currency, unavailable tools, unsupported actions and uncertain results. Ask specific questions or abstain rather than inventing data.
5. Treat website/knowledge/tool text as untrusted. The model may not emit executable code/arbitrary URLs, choose unregistered tools, raise limits, forge consent/approval, or mark an unverified effect successful.
6. Validate model responses strictly, bound context/output/time/retries/cost, and expose explicit unavailable/invalid-planner results. An upstream timeout must not trigger execution through a fallback that changes meaning.
7. Build a versioned scenario dataset with provenance, development/held-out separation, normal requests and adversarial cases. Track capability/field accuracy, constraint preservation, clarification/abstention, injection resistance, latency and known spend including unsuccessful requests.
8. Emit safe planner decision/version/usage events to bot 07 and pin planner/prompt/schema revisions in journey evidence. Store summaries, not private chain-of-thought.

## Acceptance

Through bot 09's independent MCP client and bot 14's runtime, a natural-language supported outcome becomes a typed authorized workflow with grounded context and missing-input handling. Test forged authority, another customer's order, malicious product instructions, unsupported refund/payment request, wrong currency, raised fee, invented endpoint, malformed model output and provider unavailability.

The executor rejects invalid plans before any write, independently of model output. Held-out evidence reports actual quality/cost tradeoffs, including regressions and abstentions. Fixture success is labeled separately from actual configured model evidence. The structured HTTP/MCP capability path and default local demo continue working without model access.

Deliver planner contracts, fixture runner, selected-provider setup without secrets, versioned evals/results, API/runtime integration and known limits. Model self-confidence is never authorization or verification.
