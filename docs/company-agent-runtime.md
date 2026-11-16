# Company-agent runtime (`company-agent/v1`)

Owner: bot 14 (wave 2, Slice B). Contract module: `gateway/agent/contract.py`. Examples:
`gateway/agent/examples/*.json` (validated by `tests/agent/test_contract.py`).

**Status:** contract published; runtime behaviour lands in a follow-up PR. Until then nothing
under `/v1/agent` is routed. This document states the contract that bots 09 (protocol
adapter), 10 (planner) and 13 (knowledge) build against.

## What the company agent does

The company agent accepts a business outcome from an authenticated external agent, consults
scoped company knowledge, proposes a bounded typed plan, and coordinates authorized execution
through the **existing engine** (`Engine.create` / `Engine.approve` / `Engine.get` /
`Engine.reconcile`). It returns verified results, a clarification, or a clear next step.

It is not a second orchestrator. Each executable step becomes one ordinary engine intent with
the engine's own idempotency key, policy check, approval binding, durable operation,
reconciliation and verification. The runtime only sequences steps and composes the answer.

## Trust boundaries

| Comes from | Never from |
|---|---|
| Tenant, principal, customer, grant, scopes: the authenticated bearer (`gateway/auth.py`) | Request body, outcome text, planner output, knowledge, connector output |
| Permitted capabilities: scopes ∩ tenant-enabled capabilities (bot 12 runtime connections) | Planner or knowledge |
| Constraints (fee ceiling, budgets): the customer's request revision | Planner, business objectives |
| Approval: an independently authenticated operator through `POST /v1/intents/{id}/approval` | The calling agent, a model |
| Order ownership / status / eligibility: the engine and bound connector | Knowledge (bot 13) or a model |

All request models forbid unknown fields, so `tenant_id`, `customer_id`, `approval`, `plan`
and similar fields in a body are rejected with `422`.

## HTTP surface (runtime PR)

All paths require `Authorization: Bearer <agent key>`; the request key is tenant- and
principal-scoped.

| Method and path | Body | Notes |
|---|---|---|
| `POST /v1/agent/requests` + `Idempotency-Key` | `AgentRequest` | Same key + same body replays; different body is `409 request_key_conflict` |
| `GET /v1/agent/requests/{id}` | — | Advances queued/approved/verification steps through the engine, then returns `AgentRequestView` |
| `POST /v1/agent/requests/{id}/continuations` + `Idempotency-Key` | `AgentContinuation` | Only in `needs_input`; `revision` must be current |
| `POST /v1/agent/requests/{id}/cancel` | `CancelRequest` | Stops future dispatch; committed effects are reported, never reversed |

Approval stays on the existing operator route against the step's `intent_id`
(`POST /v1/intents/{intent_id}/approval` with the engine plan hash). The agent key cannot approve.

MCP (bot 09, optional, off by default) maps tools to these same paths through the in-process
ASGI pattern in `gateway/transports/mcp.py`: `afi_agent_request`, `afi_agent_status`,
`afi_agent_continue`, `afi_agent_cancel`. No adapter calls the engine or a connector directly.

## Request

```json
{"outcome": {"kind": "structured", "capability": "returns.create", "input": {"order_id": "ord_1001"}},
 "constraints": {"max_fee_cents": 0}}
```

```json
{"outcome": {"kind": "natural_language", "text": "Please return order ord_1001 because it was the wrong size"},
 "constraints": {"max_fee_cents": 0, "max_steps": 4}}
```

* `outcome`: `structured` (a registered capability plus possibly incomplete input) or
  `natural_language` (≤ 1000 chars, untrusted; selects only registered capabilities).
* `constraints` (`AgentConstraints`): `max_fee_cents` (0–100000), `currency` (`USD`),
  `max_steps` (≤ 8), `max_provider_calls` (≤ 16), `max_elapsed_seconds` (≤ 86400).
* `note`: inert context, never an instruction.
* Clarification: `AgentContinuation {revision, answers, constraints?}` creates revision N+1.
  Plans and approvals of earlier revisions are never reused.

## States

`RequestStatus`:

| Status | Meaning | Next action |
|---|---|---|
| `needs_input` | Named fields missing or conflicting (`clarification`) | `provide_input` |
| `planning` | Accepted; plan being produced and validated | `poll` |
| `awaiting_approval` | A write step's exact engine plan awaits an operator | `wait_for_approval` |
| `queued` | Next step accepted, waiting for dispatch (outbox/worker) | `poll` |
| `running` | A step is executing through the engine | `poll` |
| `verification_pending` | A write's outcome is unknown; dependent steps are stopped; resolved only by engine reconciliation | `poll` (never resubmit) |
| `completed` | Every step finished; writes verified | `none` |
| `denied` | Refused by policy, authority, operator, or unsupported outcome | `none` / `submit_new_request` |
| `failed` | Could not complete; `error` and `effects` say what happened | `contact_business` / `submit_new_request` |
| `partial` | A verified effect exists and a later step did not complete | `contact_business` |
| `cancelled` | Caller stopped future dispatch; committed effects listed | `none` |

Terminal: `completed`, `denied`, `failed`, `partial`, `cancelled`. Step statuses (`StepStatus`)
are `pending`, `running`, `awaiting_approval`, `verification_pending`, `succeeded`, `denied`,
`failed`, `skipped`, `cancelled`. Engine intent statuses map as
`needs_input→needs_input`, `pending_approval→awaiting_approval`,
`verification_pending→verification_pending`, `succeeded→succeeded`, `denied→denied`,
`failed→failed`. Existing `/v1/intents` records are unchanged.

## Plan / step graph

`AgentPlan {id, revision, planner, steps[1..8], constraints, policy_version, knowledge_revisions, digest, created_at, expires_at}`.

`PlanStep {id, kind: read|evaluate|write, capability, capability_version, evaluator, binding, input, depends_on, preconditions, verifier, requires_approval, status, intent_id, error}`.

* `binding` pins the connector id and fingerprint the step was planned against; if the tenant
  rebinds before dispatch the plan is `plan_stale`.
* `input` values may reference earlier step outputs as `"$<step_id>.result.<path>"`.
* `evaluate` steps run registered evaluators (`return_eligibility@1`) on authoritative reads.
  They are advisory: the engine still decides eligibility and can deny.
* `digest` covers steps (without status), constraints, policy version, knowledge revisions and
  binding pins. Any change produces a new plan.
* `constraints` are copied from the request revision, never from the planner.

The fixture workflow ("own order → evaluate return → plan return → approval → create → verify"):

1. `s1_read_order` — `orders.track` through the engine (ownership enforced there).
2. `s2_evaluate_return` — `return_eligibility@1` on the read result.
3. `s3_create_return` — `returns.create` through the engine; waits for operator approval of
   the engine plan; dispatched and verified by the engine; its receipt becomes the effect.

See `examples/response-awaiting-approval.json` and `examples/response-completed.json`.

## Next actions, citations, effects, receipts

* `NextAction {kind, message, after_seconds, fields, method, path}`; `path` is always a fixed
  gateway path, never a provider URL.
* `Citation {source_id, revision, title, excerpt, url, retrieved_at, freshness}` from bot 13.
* `Effect {step_id, kind: return_created, state: verified|unknown, intent_id, operation_id, resource}`.
  Reads are not effects. `unknown` means reconciliation is pending.
* `AgentReceipt` (`company-agent-receipt/v1`) is issued only for `completed` or `partial`.
  It references each step's engine intent, engine receipt and operation, plus planner,
  policy and knowledge revisions and a bounded `statement` ("not a refund").

## Errors

`AgentError {code, message, step_id, cause}`. Codes: `unsupported_request`,
`capability_not_permitted`, `planner_output_invalid`, `planner_unavailable`,
`budget_exceeded`, `plan_expired`, `plan_stale`, `revision_conflict`, `revision_not_allowed`,
`request_key_conflict`, `not_cancellable`, `step_denied`, `step_failed`, `outcome_unknown`.
`cause` carries the engine's stable code (for example `fee_constraint_exceeded`,
`return_window_closed`, `order_not_found`). HTTP errors use the existing
`{"error": {"code", "message"}}` envelope.

## Planner interface (bot 10)

```python
class Planner(Protocol):
    ref: PlannerRef                      # {id, version, kind: deterministic_fixture|model}
    def plan(self, request: PlannerInput) -> PlanProposal | NeedsInputProposal | UnsupportedProposal: ...
```

* `PlannerInput {contract, revision, outcome, structured_input, constraints, capabilities[PlannerCapability], knowledge: KnowledgeContext, max_steps}`.
  Capabilities are already filtered to what the caller may use; no secrets or endpoints.
* `PlanProposal {kind: plan, normalized, steps[ProposedStep], citations, summary}`;
  `ProposedStep {id, kind, capability, evaluator, input, depends_on}` — nothing else.
* `NeedsInputProposal {kind: needs_input, normalized, missing_fields, conflicts, summary}`.
* `UnsupportedProposal {kind: unsupported, reason, summary}`.
* Raise `PlannerUnavailable` to fail closed (`planner_unavailable`). There is no silent
  fallback to a different planner.

The runtime treats proposals as untrusted: unknown capabilities, evaluators, fields, URLs,
cycles, dangling dependencies, write steps without a preceding read, or more steps than the
budget fail as `planner_output_invalid` before any dispatch. The deterministic fixture
(`gateway/agent/planner.py`, runtime PR) is the default; a model planner is opt-in config.

## Knowledge interface (bot 13)

```python
class KnowledgeSource(Protocol):
    def retrieve(self, *, tenant_id: str, audience: Literal["customer", "operator"], query: str,
                 capabilities: list[str]) -> KnowledgeContext: ...
```

`KnowledgeContext {status: found|no_evidence|stale|conflicting, items[KnowledgeItem ≤ 8]}`;
`KnowledgeItem {source_id, revision, title, excerpt, url, audience, retrieved_at, freshness}`.
Tenant and audience come from the authenticated context. Knowledge informs explanations and
planning; it never establishes ownership, eligibility, fees or authority. Until bot 13 lands,
a fixture source supplies the demo returns policy.

## Versioning

`company-agent/v1` is additive-only: new optional fields and new enum values are announced
here first. Removing or retyping a field means `company-agent/v2`. Responses always carry
`contract`; receipts carry `version`.

## Storage (runtime PR)

Tenant-scoped SQLite tables owned by `gateway/agent/` (as `gateway/websites` does). No
migration in wave 2; the PostgreSQL follow-up is listed for bot 03.
