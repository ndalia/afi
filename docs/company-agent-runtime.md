# Company-agent runtime (`company-agent/v1`)

Owner: bot 14 (wave 2, Slice B). Contract module: `gateway/agent/contract.py`. Examples:
`gateway/agent/examples/*.json` (validated by `tests/agent/test_contract.py`).

**Status:** contract and local runtime merged (wave 2). `/v1/agent/*` is served by
`gateway/agent/service.py:CompanyAgent`. The gateway's default planner is bot 10's deterministic
`CompanyAgentPlanner` (`gateway/intake/company_agent.py`, no model; `GATEWAY_PLANNER`, see
`docs/intake-evaluation.md`), and knowledge comes from bot 13's `app.state.knowledge`
(`docs/knowledge.md`). `CompanyAgent` built without a planner still falls back to the
`FixturePlanner` in `gateway/agent/planner.py` (tests), and the fixture knowledge in
`gateway/agent/knowledge.py` is used only when the app has no knowledge service. This document
states the contract that the protocol adapters (bot 09), the planner (bot 10) and knowledge
(bot 13) build against.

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

## HTTP surface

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

MCP (bot 09, optional, off by default) maps tools to these same paths (agreed names) through the in-process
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

`AgentPlan {id, revision, planner, steps[1..8], constraints, policy_version, knowledge (KnowledgePin), digest, created_at, expires_at}`.

`PlanStep {id, kind: read|evaluate|write, capability, capability_version, evaluator, binding, input, depends_on, preconditions, verifier, requires_approval, status, intent_id, error}`.

* `binding` pins the connector id and fingerprint the step was planned against; if the tenant
  rebinds before dispatch the plan is `plan_stale`.
* `input` values may reference earlier step outputs as `"$<step_id>.result.<path>"`.
* `evaluate` steps run registered evaluators (`return_eligibility@1`) on authoritative reads.
  They are advisory: the engine still decides eligibility and can deny.
* `digest` covers steps (without status), constraints, policy version, the knowledge pin and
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
* `citations` are bot 13's `Citation` objects (knowledge-context/v1), unchanged.
* `Effect {step_id, kind: return_created, state: verified|unknown, intent_id, operation_id, resource}`.
  Reads are not effects. `unknown` means reconciliation is pending.
* `AgentReceipt` (`company-agent-receipt/v1`) is issued only for `completed` or `partial`.
  It references each step's engine intent, engine receipt and operation, plus planner,
  policy version and knowledge pin and a bounded `statement` ("not a refund").

## Errors

`AgentError {code, message, step_id, cause}`. Codes: `unsupported_request`,
`capability_not_permitted`, `planner_output_invalid`, `planner_unavailable`,
`budget_exceeded`, `plan_expired`, `plan_stale`, `revision_conflict`, `revision_not_allowed`,
`request_key_conflict`, `not_cancellable`, `step_denied`, `step_failed`, `outcome_unknown`.
`cause` carries the engine's stable code (for example `fee_constraint_exceeded`,
`return_window_closed`, `order_not_found`). HTTP errors use the gateway's existing
envelope, `{"detail": {"code", "message"}}` (validation errors: `{"detail": {"code": "invalid_request",
"errors": [...]}}`); there is no second error shape. `AgentError` is the `error` field of a
`200` `AgentRequestView` for a request that reached a terminal state, not an HTTP error body.

## Planner interface (bot 10 implements; the runtime validates)

```python
class Planner(Protocol):
    ref: PlannerRef   # {id, version, evidence_class: deterministic_fixture|recorded_fixture|model,
                      #  prompt_revision?, schema_revision?, provider?, model?}
    def plan(self, request: PlannerInput) -> PlanProposal | NeedsInputProposal | UnsupportedProposal: ...
```

* `PlannerInput {contract, request_id, revision, authority (server-side: tenant_id, principal_id,
  customer_id, scopes), permitted[PlannerCapability] (engine.capabilities() ∩ enabled), outcome
  (untrusted text), structured (answers so far), constraints (copied, never changed), knowledge
  (bot 13 KnowledgeContext), policy (ExecutablePolicy: the engine's authoritative policy, read
  in-process and pinned), budget {max_steps ≤ 8 from the request, planner_calls_remaining, deadline}}`.
* Every proposal carries optional `summary` (≤ 300 chars), `notices[] {code: authority_claim_ignored |
  endpoint_ignored | constraint_change_ignored | knowledge_instruction_ignored | unsupported_part_ignored |
  customer_reference_ignored | outcome_assertion_ignored | knowledge_conflict_executable_policy_used | other, message}`, `usage {planner_calls, input_tokens?, output_tokens?, cost_cents (null when unknown)}`
  and `citations` (bot 13 `citation_id`s from the input).
* `PlanProposal {kind: plan, normalized, steps[ProposedStep]}`; `ProposedStep {id, kind, capability, evaluator,
  input, depends_on}` and nothing else. `NeedsInputProposal {kind: needs_input, normalized, missing_fields,
  conflicts}`. `UnsupportedProposal {kind: unsupported, reason}`.
* `PlannerUnavailable(code)` with `code` in `planner_not_configured | planner_disabled | provider_unavailable |
  provider_timeout | budget_exhausted | malformed_output | validation_failed`. The runtime fails closed with
  `planner_unavailable` (`cause` = code). There is no silent fallback to another planner.

The runtime re-validates every proposal: unknown capabilities, evaluators, fields, URLs or citations,
order ids that differ from the request, cycles, dangling dependencies, a write without a preceding
authoritative order read, or more steps than the budget fail before any dispatch. The gateway's
default is the deterministic `CompanyAgentPlanner`; `FixturePlanner` (`gateway/agent/planner.py`) is for
tests, and a model planner is opt-in configuration (`GATEWAY_PLANNER=model`).

## Knowledge (bot 13 owns `knowledge-context/v1`)

The runtime calls `app.state.knowledge.context(actor, RetrievalRequest) -> KnowledgeContext`
(`KnowledgeProvider` protocol); tenant and audience come from the principal. `contract.py`
imports `RetrievalRequest`, `KnowledgeContext`, `Citation` and `SourceRevisionRef` from bot 13's
`gateway/knowledge/schemas.py` (#62, merged). Statuses are
`answerable|no_evidence|stale_evidence|conflicting_evidence`; citation ids are `<revision_id>:p<n>`.

* Plans and receipts pin `knowledge: KnowledgePin {status, citation_ids, source_revisions, index_version,
  executable_policy_version}`; the plan digest covers it.
* Knowledge informs explanations and clarifications only. Ownership, eligibility, fees and authority come
  from the engine (`orders.track`, current policy). On `stale_evidence` or `conflicting_evidence` the
  runtime never takes a value from prose. It reads executable policy in-process from the engine
  (`Engine.policy`), pins its version in the plan and passes it to the planner as `policy`. It never follows
  `authoritative_lookups[].via` (for agents that is `operator_handoff`) and never calls a write capability to
  discover policy; orders are read by the plan's own `orders.track` step.
* The fixture provider (`gateway/agent/knowledge.py`, the demo returns-policy passage) is used only when the
  app has no `app.state.knowledge`.

## Engine semantics the runtime relies on

* **Fixed step keys.** Each read/write step has `idempotency_key = agent:<request id>:r<revision>:<step id>`,
  persisted before `Engine.create`. A retry, a crash or a concurrent poll replays the same engine intent;
  a new revision gets new keys, so earlier approvals are never reused.
* **Digest vs plan hash.** `AgentPlan.digest` is the runtime's digest of the whole plan. Operators approve the
  engine's per-intent `plan_hash`, shown as `PlanStep.engine_plan_hash` on a write awaiting approval. They differ.
* **Approval outcomes** (from the write step's engine intent):

  | Engine result | Step | Request | Next action |
  |---|---|---|---|
  | `operator_denied` | `denied` | `denied` (`step_denied`) | `none` |
  | `approval_expired` (approval TTL passed), or plan deadline passed while still pending | `failed` | `failed` (`step_failed` / `plan_expired`) | `submit_new_request` |
  | `plan_changed` (approval invalidated) | `denied` | `denied` | `submit_new_request` |
  | `policy_changed` (policy published after planning) | `denied` | `denied` | `submit_new_request` |

* **Policy publish makes a plan stale.** The plan pins `policy_version`; before every dispatch the runtime compares
  it with `Engine.policy` and stops with `plan_stale`. A write already awaiting approval is denied by the engine
  (`policy_changed`) when the operator approves it.
* **Fee ceiling is a total.** `constraints.max_fee_cents` bounds the sum of fees across all steps;
  `budget.planned_fee_cents` is that sum. Today a plan holds at most one write (one fee). Each engine write
  also carries the ceiling, which the engine enforces again.
* **Cancel and a write awaiting approval.** Cancel withdraws the write and it is never executed. Withdrawal needs
  `Engine.withdraw(actor, intent_id)` (own agent principal, `pending_approval` only → intent `denied`,
  `customer_withdrew`), deferred to a later bot 02 PR. Until it exists the runtime answers `409 not_cancellable` rather than
  leave an approvable intent behind.

## Versioning

`company-agent/v1` is additive-only: new optional fields and new enum values are announced
here first. Removing or retyping a field means `company-agent/v2`. Responses always carry
`contract`; receipts carry `version`.


## Runtime behaviour

* **Sequencing.** `CompanyAgent` advances the plan on submit, continuation and every `GET`.
  Each `read`/`write` step calls `Engine.create` with the deterministic key
  `agent:<request id>:r<revision>:<step id>`, persisted as `running` before the call, so a
  retry or crash replays the same engine intent. A step that already has an `intent_id` is
  refreshed with `Engine.get`. `evaluate` steps run `return_eligibility@1` on the read result
  and the current policy (delivered, inside the window, fee ≤ `max_fee_cents`); they can stop
  a plan early but never authorize anything. The engine re-checks everything at write time.
* **Before each dispatch:** plan not expired, revision deadline not passed, provider-call
  budget left, capability still in scopes ∩ enabled, connector binding and fingerprint
  unchanged (`plan_stale` otherwise). Plans above `max_steps` are refused before any dispatch.
* **Approval** is the engine's: the write step waits in `awaiting_approval` until an operator
  approves or denies the engine plan on `/v1/intents/{intent_id}/approval`. The agent key
  cannot approve.
* **Uncertainty.** An engine `verification_pending` write makes the request
  `verification_pending` with an `unknown` effect and no receipt. The runtime never retries
  it and does not call reconcile itself (reconciliation stays an operator/worker action); the
  next `GET` after reconciliation completes the request.
* **Stops.** A denied/failed step skips the remaining steps; the request is `partial` if a
  verified effect exists, otherwise `denied`/`failed`. The fixture plan has its only write
  last, so `partial` arises only for planners that put reads after a write (rejected today).
* **Cancel** is accepted while no step is in flight (`needs_input`, `planning`, between
  steps). With a write awaiting approval it returns `409 not_cancellable`: the engine has no
  customer-withdrawal transition (deferred to a later bot 02 PR; see Follow-ups).
* **`queued`** is reserved for the PostgreSQL outbox mode; the inline SQLite demo goes
  straight from `running` to the engine result.
* **Budgets:** `provider_calls` counts engine dispatches (`Engine.create`), not status reads;
  `planner_calls` is capped at 3 per request across revisions.

## Storage

Tenant-scoped SQLite tables `agent_requests` and `agent_continuations`, created by
`gateway/agent/store.py` in the gateway's SQLite file (as `gateway/websites` does). Every
query filters by tenant and principal (and customer on read). No migration in wave 2.

## Follow-ups

* **Bot 03 (PostgreSQL, done):** migration `0010` adds `agent_requests` (PK `(tenant_id, id)`,
  `UNIQUE (tenant_id, principal_id, request_key)`, `document jsonb`) and `agent_continuations`
  (PK `(tenant_id, principal_id, request_id, continuation_key)`), both under tenant RLS.
  `gateway/agent/postgres.py` stores requests there when `GATEWAY_DATABASE_URL` is set, and a
  transaction-scoped advisory lock per request serializes changes across gateway processes in
  addition to the in-process per-request lock.
* **Bot 02 (engine change, deferred to a later PR; not made here):** a customer-withdrawal transition,
  `Engine.withdraw(actor, intent_id)`, allowed for the intent's own agent principal only
  while `pending_approval`, setting the approval to `withdrawn` and the intent to `denied`
  with `customer_withdrew`. With it, cancel can also stop a write that awaits approval.
* **Bot 09 (done, #61 and #63):** the standalone HTTP client, and MCP tools over the four
  `/v1/agent/requests` routes via the in-process ASGI pattern; no direct service or engine calls.
* **Bot 10 (done, #67):** `gateway/app.py` passes `IntakeService.runtime_planner()` (`CompanyAgentPlanner`)
  as `planner=`; `FixturePlanner` stays for tests.
* **Bot 13 (done, #62):** nothing to wire: the runtime calls `app.state.knowledge.context` (#62) and falls back to
  the fixture only when no knowledge service is configured.

## Run it

```bash
.venv/bin/python -m uvicorn gateway.app:app --host 127.0.0.1 --port 8000
curl -s -X POST localhost:8000/v1/agent/requests -H 'Authorization: Bearer demo-agent-key' \
  -H 'Idempotency-Key: demo-1' -H 'Content-Type: application/json' \
  -d '{"outcome":{"kind":"natural_language","text":"Please return order ord_1001 because it was the wrong size"}}'
# -> awaiting_approval; approve plan.steps[2].intent_id as demo-operator-key on /v1/intents/{id}/approval
curl -s localhost:8000/v1/agent/requests/<id> -H 'Authorization: Bearer demo-agent-key'   # -> completed
```
