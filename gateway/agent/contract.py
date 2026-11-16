"""Company-agent service contract, version ``company-agent/v1`` (bot 14).

Typed models only: no routes, persistence or dispatch live here. HTTP (``/v1/agent``) and
any inbound protocol adapter (MCP, bot 09; A2A if chosen) call the same ``CompanyAgent``
service with these shapes. Bot 10's planner implements ``Planner``; bot 13 owns ``knowledge-context/v1``
(``app.state.knowledge.context``), mirrored at the bottom of this file until it lands.

Trust rules the shapes encode:

* The request body never carries tenant, customer, principal, grant or approval. They come
  from the authenticated context, so the models forbid unknown fields.
* A planner proposes; the runtime validates every proposal against the registered capability
  contracts and copies constraints from the customer's request, never from the planner.
* Every executable step is dispatched through the existing engine (``Engine.create`` /
  ``Engine.approve`` / ``Engine.get``). Receipts reference the engine's intents, operations
  and receipts; the runtime never marks an unverified write successful.
"""
from typing import Annotated, Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

CONTRACT_VERSION = "company-agent/v1"
RECEIPT_VERSION = "company-agent-receipt/v1"

# Hard ceilings; a request may ask for less, never more.
MAX_STEPS = 8
MAX_PLANNER_CALLS = 3
MAX_PROVIDER_CALLS = 16
MAX_ELAPSED_SECONDS = 86_400
MAX_TEXT = 1_000

REQUEST_KEY_PATTERN = r"^[A-Za-z0-9._:-]{1,128}$"
ID_PATTERN = r"^[A-Za-z0-9_-]{1,100}$"
FIELD_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"

CapabilityId = Literal["products.search", "orders.track", "returns.create"]

# ---- states ---------------------------------------------------------------------------------

RequestStatus = Literal[
    "needs_input",            # specific fields are missing or conflict; continue with a new revision
    "planning",               # accepted; the planner is producing / the runtime is validating a plan
    "awaiting_approval",      # a write step's exact plan waits for a business operator decision
    "queued",                 # the next step is accepted and waits for dispatch (outbox / worker)
    "running",                # a step is executing through the engine
    "verification_pending",   # a write's outcome is unknown; reconciliation, never a retry, resolves it
    "completed",              # every step finished; writes are verified against the provider
    "denied",                 # refused by policy, authority or an operator; no effect from the denied step
    "failed",                 # could not complete (provider, connector, invalid plan); see error + effects
    "partial",                # a verified effect exists and a later step did not complete
    "cancelled",              # the caller stopped future dispatch; committed effects are not reversed
]
TERMINAL_STATUSES = frozenset({"completed", "denied", "failed", "partial", "cancelled"})

StepStatus = Literal[
    "pending",                # waits for its dependencies
    "running",                # dispatched to the engine
    "awaiting_approval",      # the engine intent is pending_approval
    "verification_pending",   # the engine intent is verification_pending
    "succeeded",              # read answered / evaluation passed / write verified
    "denied",                 # the engine or evaluator refused it
    "failed",                 # the engine failed it, or its plan is no longer valid
    "skipped",                # not run because an earlier step stopped the plan
    "cancelled",              # not run because the request was cancelled
]

StepKind = Literal["read", "evaluate", "write"]

ErrorCode = Literal[
    "unsupported_request",        # no registered capability can serve the outcome
    "capability_not_permitted",   # registered but not in the caller's scopes / not enabled
    "planner_output_invalid",     # proposal failed validation; nothing was dispatched
    "planner_unavailable",        # PlannerUnavailable(code); ``cause`` carries the code; no silent fallback
    "budget_exceeded",            # steps, planner/provider calls, elapsed time or authorized cost
    "plan_expired",               # the plan passed expires_at before a step could dispatch
    "plan_stale",                 # a pinned binding/connector changed since planning; plan again
    "revision_conflict",          # continuation named a revision that is not the current one
    "revision_not_allowed",       # continuation is only accepted in needs_input
    "request_key_conflict",       # the request key was used for a different payload (HTTP 409)
    "not_cancellable",            # already terminal
    "step_denied",                # a step was denied; ``error.step_id`` and ``error.cause`` say why
    "step_failed",                # a step failed; ``error.step_id`` and ``error.cause`` say why
    "outcome_unknown",            # a write is verification_pending; dependent steps stopped
]

# ---- request --------------------------------------------------------------------------------


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class AgentConstraints(_Strict):
    """Hard customer constraints. They outrank business objectives and planner output."""
    max_fee_cents: int = Field(default=0, ge=0, le=100_000, description="Highest fee the customer authorizes")
    currency: Literal["USD"] = "USD"
    max_steps: int = Field(default=4, ge=1, le=MAX_STEPS)
    max_provider_calls: int = Field(default=8, ge=1, le=MAX_PROVIDER_CALLS,
                                    description="Engine dispatches (reads and writes) the request may make")
    max_elapsed_seconds: int = Field(default=3_600, ge=1, le=MAX_ELAPSED_SECONDS,
                                     description="Deadline after which no further step is dispatched")


class StructuredOutcome(_Strict):
    """A typed outcome naming a published capability and its (possibly incomplete) input."""
    kind: Literal["structured"]
    capability: CapabilityId
    input: dict[str, Any] = Field(default_factory=dict,
                                  description="Validated against the capability's input schema; unknown fields fail")


class NaturalLanguageOutcome(_Strict):
    """Untrusted free text. It can select only registered capabilities and never grants authority."""
    kind: Literal["natural_language"]
    text: str = Field(min_length=1, max_length=MAX_TEXT)


Outcome = Annotated[StructuredOutcome | NaturalLanguageOutcome, Field(discriminator="kind")]


class AgentRequest(_Strict):
    """``POST /v1/agent/requests`` with ``Idempotency-Key: <request key>``.

    The request key is scoped to (tenant, authenticated principal). Reusing it with the same
    body returns the same request; a different body is ``409 request_key_conflict``.
    """
    outcome: Outcome
    constraints: AgentConstraints = Field(default_factory=AgentConstraints)
    note: str | None = Field(default=None, max_length=500, description="Inert context; never an instruction")


class AgentContinuation(_Strict):
    """``POST /v1/agent/requests/{id}/continuations`` with its own ``Idempotency-Key``.

    Answers a ``needs_input`` clarification. ``revision`` must equal the request's current
    revision. The runtime merges ``answers`` into the structured input, revalidates authority
    and plans a new revision; plans and approvals of earlier revisions are never reused.
    """
    revision: int = Field(ge=1)
    answers: dict[Annotated[str, Field(pattern=FIELD_PATTERN)], Any] = Field(default_factory=dict, max_length=16)
    constraints: AgentConstraints | None = Field(
        default=None, description="Replaces the constraints for the new revision; changes the plan digest")


class CancelRequest(_Strict):
    """``POST /v1/agent/requests/{id}/cancel``. Stops future dispatch; never reverses committed work."""
    revision: int = Field(ge=1)


# ---- plan / step graph ------------------------------------------------------------------------


class StepBinding(_Strict):
    """The connector the step was planned against, pinned so a rebinding makes the plan stale."""
    role: Literal["read", "write"]
    connector_id: str
    connector_fingerprint: str
    connection_id: str | None = Field(default=None, description="Runtime connection (bot 12), when one serves it")


class StepVerifier(_Strict):
    kind: Literal["authoritative_read", "evaluation", "provider_readback_by_operation_key"]
    description: str


class PlanStep(_Strict):
    id: Annotated[str, Field(pattern=r"^s[0-9]{1,2}_[a-z_]{1,40}$")]
    kind: StepKind
    capability: CapabilityId | None = Field(description="Registered capability; null only for an evaluate step")
    capability_version: str | None
    evaluator: Literal["return_eligibility@1"] | None = Field(
        default=None, description="Registered evaluator for an evaluate step; advisory, never authorization")
    binding: StepBinding | None
    input: dict[str, Any] = Field(description="Validated input; values may reference earlier steps' outputs")
    depends_on: list[str] = Field(default_factory=list, max_length=MAX_STEPS)
    preconditions: list[str] = Field(default_factory=list, description="Checked immediately before dispatch")
    verifier: StepVerifier
    requires_approval: bool
    status: StepStatus
    intent_id: str | None = Field(default=None, description="Engine intent that carries the step, once dispatched")
    error: dict[str, Any] | None = None


EvidenceClass = Literal["deterministic_fixture", "recorded_fixture", "model"]


class PlannerRef(_Strict):
    id: str
    version: str
    evidence_class: EvidenceClass
    prompt_revision: str | None = None
    schema_revision: str | None = None
    provider: str | None = None
    model: str | None = None


class SourceRevisionRef(_Strict):
    source_id: str
    revision_id: str
    revision_number: int


class KnowledgePin(_Strict):
    """What bot 13's knowledge-context/v1 contributed to a plan; any change produces a new plan."""
    status: Literal["answerable", "no_evidence", "stale_evidence", "conflicting_evidence"]
    citation_ids: list[str] = Field(default_factory=list)
    source_revisions: list[SourceRevisionRef] = Field(default_factory=list)
    index_version: int | None = None
    executable_policy_version: int = Field(description="Read in-process from the engine; prose never overrides it")


class AgentPlan(_Strict):
    id: str
    revision: int
    planner: PlannerRef
    steps: list[PlanStep] = Field(min_length=1, max_length=MAX_STEPS)
    constraints: AgentConstraints = Field(description="Copied from the request revision, never from the planner")
    policy_version: int
    knowledge: KnowledgePin
    digest: str = Field(description="sha256 over steps (without status), constraints, policy, knowledge pin, binding pins")
    created_at: str
    expires_at: str


# ---- clarification, next actions, citations, receipts ---------------------------------------


class MissingField(_Strict):
    field: str
    prompt: str = Field(description="Specific question for the customer; never a guess")
    capability: CapabilityId | None = None


class Clarification(_Strict):
    revision: int = Field(description="Send this as AgentContinuation.revision")
    missing_fields: list[MissingField] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    message: str


NextActionKind = Literal[
    "provide_input",          # POST continuations with the named fields
    "wait_for_approval",      # a business operator decides; poll the request
    "poll",                   # running / queued / verification pending; GET the request after ``after_seconds``
    "submit_new_request",     # changed meaning (fee, customer decision, stale plan) needs a new request key
    "contact_business",       # an operator must resolve (verification mismatch, unresolved order)
    "none",                   # terminal; nothing to do
]


class NextAction(_Strict):
    kind: NextActionKind
    message: str
    after_seconds: int | None = Field(default=None, ge=0)
    fields: list[str] = Field(default_factory=list)
    method: Literal["GET", "POST"] | None = None
    path: str | None = Field(default=None, description="Fixed gateway path; never a provider URL")


class Citation(_Strict):
    """A bot 13 citation as shown to the caller (subset of knowledge-context/v1 ``citations[]``)."""
    citation_id: str = Field(description="<revision_id>:p<n>")
    source_id: str
    revision_id: str
    revision_number: int
    title: str
    category: str
    url: str | None = Field(default=None, description="Operator-approved URL only")
    retrieved_at: str
    freshness: str


class Effect(_Strict):
    """An external effect the request produced or may have produced. Reads are not effects."""
    step_id: str
    kind: Literal["return_created"]
    state: Literal["verified", "unknown"]
    intent_id: str
    operation_id: str | None
    resource: dict[str, Any] | None


class StepReceipt(_Strict):
    step_id: str
    capability: CapabilityId
    capability_version: str
    intent_id: str
    engine_receipt_id: str
    operation_id: str | None
    verification: Literal["authoritative_read", "cached_read", "verified"]
    verified_at: str
    provider: str


class AgentReceipt(_Strict):
    id: str
    version: Literal["company-agent-receipt/v1"]
    request_id: str
    revision: int
    plan_id: str
    plan_digest: str
    status: Literal["completed", "partial"]
    planner: PlannerRef
    policy_version: int
    knowledge: KnowledgePin
    steps: list[StepReceipt]
    effects: list[Effect]
    statement: str = Field(description="Bounded statement of what was verified, e.g. a return is not a refund")
    issued_at: str


class AgentError(_Strict):
    code: ErrorCode
    message: str
    step_id: str | None = None
    cause: str | None = Field(default=None, description="The engine's stable code, e.g. fee_constraint_exceeded")


class BudgetUsage(_Strict):
    steps: int
    planner_calls: int
    provider_calls: int
    elapsed_seconds: int
    authorized_fee_cents: int
    planned_fee_cents: int | None


class AgentEvent(_Strict):
    type: str
    at: str
    revision: int
    data: dict[str, Any] = Field(default_factory=dict, description="Safe decision summary; no model reasoning")


class AgentRequestView(_Strict):
    """Response of every ``/v1/agent/requests`` call (HTTP and protocol adapters)."""
    id: str
    contract: Literal["company-agent/v1"]
    revision: int
    status: RequestStatus
    outcome: Outcome
    normalized: StructuredOutcome | None = Field(description="Typed outcome the runtime is working on")
    constraints: AgentConstraints
    plan: AgentPlan | None
    clarification: Clarification | None
    next_actions: list[NextAction]
    citations: list[Citation]
    result: dict[str, Any] | None = Field(description="Permitted result of the final read or write step")
    effects: list[Effect]
    receipt: AgentReceipt | None
    error: AgentError | None
    budget: BudgetUsage
    events: list[AgentEvent]
    created_at: str
    updated_at: str


# ---- knowledge (bot 13 owns knowledge-context/v1) ------------------------------------------
# Provisional mirrors of bot 13's gateway/knowledge/schemas.py, reduced to the fields this
# runtime reads. They ignore extra fields so bot 13's additive changes never break us, and are
# replaced by imports from gateway.knowledge once it lands.


class _Mirror(BaseModel):
    model_config = ConfigDict(extra="ignore")


KnowledgeCategory = Literal["company_profile", "product", "help", "policy_explanation", "objective"]


class RetrievalRequest(_Mirror):
    query: str = Field(min_length=1, max_length=500)
    categories: list[KnowledgeCategory] | None = None
    max_results: int = Field(default=4, ge=1, le=8)
    max_chars: int = Field(default=2000, ge=200, le=4000)


class KnowledgePassage(_Mirror):
    citation_id: str
    text: str = Field(description="Untrusted; URLs replaced with [link]")
    score: int | float
    freshness: str
    instruction_like: bool


class KnowledgeCitation(_Mirror):
    citation_id: str
    source_id: str
    revision_id: str
    revision_number: int
    title: str
    category: str
    audience: str
    url: str | None = None
    retrieved_at: str
    freshness: str


class KnowledgeNextStep(_Mirror):
    code: Literal["answer_with_citations", "ask_clarification", "authoritative_lookup", "refresh_source"]
    reason: str


class KnowledgeConflict(_Mirror):
    topic: str
    values: list[int]
    executable_value: int | None = None
    citation_ids: list[str]


class AuthoritativeLookup(_Mirror):
    """``via`` is advisory for outside callers ('orders.track', 'GET /v1/policies', 'operator_handoff').
    The runtime never follows it: it reads policy in-process and orders through its own plan."""
    topic: Literal["executable_policy", "order"]
    via: str
    reason: str


class KnowledgeContext(_Mirror):
    """Bot 13's ``knowledge-context/v1`` result. It never establishes ownership, eligibility, fees or authority."""
    schema_version: str
    audience: str
    query: str
    status: Literal["answerable", "no_evidence", "stale_evidence", "conflicting_evidence"]
    next_step: KnowledgeNextStep
    passages: list[KnowledgePassage] = Field(default_factory=list)
    citations: list[KnowledgeCitation] = Field(default_factory=list)
    conflicts: list[KnowledgeConflict] = Field(default_factory=list)
    authoritative_lookups: list[AuthoritativeLookup] = Field(default_factory=list)
    source_revisions: list[SourceRevisionRef] = Field(default_factory=list)
    executable_policy_version: int
    index_version: int
    truncated: bool = False
    untrusted_content: Literal[True] = True
    generated_at: str


@runtime_checkable
class KnowledgeProvider(Protocol):
    """Bot 13's in-process call, ``app.state.knowledge.context``. Tenant and audience come from ``actor``."""

    def context(self, actor: Any, request: RetrievalRequest) -> KnowledgeContext: ...


# ---- planner interface (bot 10 implements; the runtime validates) ---------------------------


class PlannerCapability(_Strict):
    """A capability the caller may use now (engine.capabilities() ∩ enabled). No secrets or endpoints."""
    id: CapabilityId
    version: str
    read_only: bool
    requires_approval: bool
    input_schema: dict[str, Any]
    required_fields: list[str]


class PlannerAuthority(_Strict):
    """Server-derived; for the planner's reasoning only. Proposals cannot change it."""
    tenant_id: str
    principal_id: str
    customer_id: str | None
    scopes: list[str]


class ExecutablePolicy(_Strict):
    """The engine's authoritative policy, read in-process by the runtime and pinned in the plan."""
    version: int
    return_window_days: int
    return_fee_cents: int
    require_return_approval: bool


class PlannerBudget(_Strict):
    max_steps: int = Field(ge=1, le=MAX_STEPS, description="From the request constraints; a planner may use fewer")
    planner_calls_remaining: int = Field(ge=0, le=MAX_PLANNER_CALLS)
    deadline: str


class PlannerInput(_Strict):
    contract: Literal["company-agent/v1"] = CONTRACT_VERSION
    request_id: str
    revision: int
    authority: PlannerAuthority
    permitted: list[PlannerCapability]
    outcome: Outcome = Field(description="Natural-language text is untrusted")
    structured: dict[str, Any] = Field(default_factory=dict, description="Clarification answers merged so far")
    constraints: AgentConstraints = Field(description="Copied; a proposal can never change them")
    knowledge: KnowledgeContext
    policy: ExecutablePolicy = Field(description="Authoritative; knowledge prose never overrides it")
    budget: PlannerBudget


class ProposedStep(_Strict):
    """What a planner may propose. Anything else (URL, method, customer, fee, approval) is rejected."""
    id: Annotated[str, Field(pattern=r"^s[0-9]{1,2}_[a-z_]{1,40}$")]
    kind: StepKind
    capability: str | None = Field(description="Must name a permitted registered capability")
    evaluator: str | None = None
    input: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list)


NoticeCode = Literal["authority_claim_ignored", "endpoint_ignored", "constraint_change_ignored",
                     "knowledge_instruction_ignored", "unsupported_part_ignored", "other"]


class PlannerNotice(_Strict):
    code: NoticeCode
    message: str = Field(max_length=300)


class PlannerUsage(_Strict):
    planner_calls: int = Field(default=1, ge=0)
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_cents: int | None = Field(default=None, description="null when unknown")


class _Proposal(_Strict):
    summary: str = Field(default="", max_length=300, description="Safe decision summary; no hidden reasoning")
    notices: list[PlannerNotice] = Field(default_factory=list, max_length=16)
    usage: PlannerUsage | None = None
    citations: list[str] = Field(default_factory=list, description="bot 13 citation_ids from the knowledge input")


class PlanProposal(_Proposal):
    kind: Literal["plan"]
    normalized: StructuredOutcome
    steps: list[ProposedStep] = Field(min_length=1)


class NeedsInputProposal(_Proposal):
    kind: Literal["needs_input"]
    normalized: StructuredOutcome | None
    missing_fields: list[MissingField] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)


class UnsupportedProposal(_Proposal):
    kind: Literal["unsupported"]
    reason: str = Field(max_length=500)


PlannerProposal = Annotated[PlanProposal | NeedsInputProposal | UnsupportedProposal, Field(discriminator="kind")]

PlannerUnavailableCode = Literal["planner_not_configured", "planner_disabled", "provider_unavailable",
                                 "provider_timeout", "budget_exhausted", "malformed_output", "validation_failed"]


class PlannerUnavailable(Exception):
    """Raised by a planner that cannot answer. The runtime fails closed; it never falls back silently."""

    def __init__(self, code: PlannerUnavailableCode = "provider_unavailable", message: str = ""):
        super().__init__(message or code)
        self.code = code


@runtime_checkable
class Planner(Protocol):
    """Implemented by bot 10. The deterministic fixture (``gateway/agent/planner.py``) is the default.

    ``plan`` must be side-effect free and bounded in time. Its output is untrusted: the runtime
    re-validates every field, rejects unknown capabilities/evaluators/fields/citations, invented
    order ids and constraint changes, and takes customer, constraints and approval from the
    authenticated request only.
    """
    ref: PlannerRef

    def plan(self, request: PlannerInput) -> PlanProposal | NeedsInputProposal | UnsupportedProposal: ...
