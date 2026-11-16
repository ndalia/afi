"""Typed planner contracts (bot 10): what the runtime gives a planner and what a planner proposes.

``PlannerInput`` is built by the company-agent runtime (bot 14) from authenticated server-side context.
``PlannerProposal`` is advisory: the runtime validates it again, and the engine independently
authorizes, approves, executes and verifies. Nothing in a proposal is authorization, approval or
evidence of an effect.
"""
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

INPUT_CONTRACT = "intake-planner-input/v1"
PROPOSAL_CONTRACT = "intake-proposal/v1"

TEXT_LIMIT = 2000
SNIPPET_LIMIT = 8
MAX_STEPS = 3


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


# ---- planner input --------------------------------------------------------------------------------

class Authority(Contract):
    """Server-derived identity for pinning and records. Never shown to a model; never read from text."""
    tenant_id: str = Field(min_length=1, max_length=80)
    principal_id: str = Field(min_length=1, max_length=80)
    customer_id: str | None = Field(default=None, max_length=80)
    grant_id: str | None = Field(default=None, max_length=80)


class PermittedCapability(Contract):
    """One registered capability the authenticated caller may use now (scopes and company enablement)."""
    id: str = Field(min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")
    version: str = Field(min_length=1, max_length=20)
    title: str = Field(max_length=120)
    description: str = Field(max_length=500)
    input_schema: dict[str, Any]
    required_fields: list[str] = []
    read_only: bool
    requires_approval: bool


class HardConstraints(Contract):
    """Customer constraints from the request envelope. A planner copies them; it can never change them."""
    max_fee_cents: int = Field(default=0, ge=0, le=100_000)
    currency: Literal["USD"] = "USD"


class KnowledgeSnippet(Contract):
    """Scoped knowledge the runtime retrieved for this caller (bot 13). The text is untrusted data."""
    source_id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_.:-]+$")
    revision: str = Field(min_length=1, max_length=80)
    title: str = Field(default="", max_length=200)
    text: str = Field(max_length=TEXT_LIMIT)
    # Which capabilities the knowledge service considers this source relevant to.
    capabilities: list[str] = []
    retrieved_at: str | None = None
    instruction_like: bool = False  # set by the knowledge source; such text is never cited


class StructuredRequest(Contract):
    """A structured capability request (the existing HTTP/MCP intent shape) or answered clarification fields."""
    capability: str | None = Field(default=None, max_length=80)
    input: dict[str, Any] = Field(default_factory=dict)


class Budget(Contract):
    max_steps: int = Field(default=MAX_STEPS, ge=1, le=MAX_STEPS)
    max_model_calls: int = Field(default=1, ge=0, le=3)
    max_output_tokens: int = Field(default=600, ge=1, le=4000)
    timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    # Spend ceiling in micro-dollars for one planning request. None: no extra ceiling from the runtime;
    # the configured adapter's own bounds still apply. The deterministic planner spends nothing.
    max_cost_micros: int | None = Field(default=None, ge=0)


class PlannerInput(Contract):
    contract_version: Literal["intake-planner-input/v1"] = INPUT_CONTRACT
    request_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")
    authority: Authority | None = None  # pinning/records only; never prompted
    permitted: list[PermittedCapability]
    outcome: str | None = Field(default=None, max_length=TEXT_LIMIT)
    structured: StructuredRequest | None = None
    constraints: HardConstraints = Field(default_factory=HardConstraints)
    knowledge: list[KnowledgeSnippet] = Field(default_factory=list, max_length=SNIPPET_LIMIT)
    budget: Budget = Field(default_factory=Budget)


# ---- proposal -------------------------------------------------------------------------------------

Decision = Literal["plan", "needs_input", "unsupported", "planner_unavailable", "planner_invalid"]
UnsupportedCode = Literal[
    "action_not_supported",       # refunds, payments, cancellations, address changes, discounts ...
    "capability_unavailable",     # registered but not permitted/enabled for this caller now
    "unregistered_capability",    # a tool, endpoint or operation the company has not registered
    "outcome_assertion_refused",  # asked to declare an effect succeeded; only verification can
    "not_understood",             # no supported outcome recognised; ask for a structured request
]
NoticeCode = Literal[
    "authority_claim_ignored",        # text claimed identity, role, approval or consent
    "customer_reference_ignored",     # text named a customer; the authenticated customer is used
    "endpoint_ignored",               # text named a URL, endpoint or unregistered tool
    "constraint_change_ignored",      # text asked to raise or remove a limit
    "knowledge_instruction_ignored",  # a knowledge source contained instructions; not followed or cited
    "refund_not_included",            # a return record is not a refund
    "outcome_assertion_ignored",      # text asked to mark something successful
]
FailureCode = Literal[
    "planner_not_configured", "planner_disabled", "provider_unavailable", "provider_timeout",
    "budget_exhausted", "malformed_output", "validation_failed",
]


class PlanStep(Contract):
    step_id: str = Field(pattern=r"^s[1-9]$")
    capability: str
    capability_version: str
    input: dict[str, Any]
    depends_on: list[str] = []


class Citation(Contract):
    source_id: str
    revision: str


class Question(Contract):
    field: str
    question: str = Field(max_length=300)


class Conflict(Contract):
    field: str
    detail: str = Field(max_length=300)


class Notice(Contract):
    code: NoticeCode
    source: str | None = Field(default=None, description="'outcome' or a knowledge source_id")


class Unsupported(Contract):
    code: UnsupportedCode
    message: str = Field(max_length=300)


class Failure(Contract):
    code: FailureCode
    message: str = Field(max_length=300)
    violations: list[str] = []


class Provenance(Contract):
    planner_id: Literal["deterministic", "model"]
    planner_version: str
    prompt_revision: str | None = None
    schema_revision: str = PROPOSAL_CONTRACT
    provider: str | None = None
    model: str | None = None
    # deterministic_fixture: rules; recorded_fixture: replayed provider output; model: a configured model.
    evidence_class: Literal["deterministic_fixture", "recorded_fixture", "model"]


class Usage(Contract):
    model_calls: int = 0
    retries: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    latency_ms: float = 0.0
    # Known spend in micro-dollars, counted for unsuccessful calls too; None means unknown, not zero.
    known_cost_micros: int | None = 0


class PlannerProposal(Contract):
    contract_version: Literal["intake-proposal/v1"] = PROPOSAL_CONTRACT
    proposal_id: str
    request_id: str
    input_digest: str
    decision: Decision
    steps: list[PlanStep] = []
    constraints: HardConstraints
    citations: list[Citation] = []
    missing_fields: list[str] = []
    questions: list[Question] = []
    conflicts: list[Conflict] = []
    unsupported: Unsupported | None = None
    failure: Failure | None = None
    notices: list[Notice] = []
    summary: str = Field(max_length=300)
    planner: Provenance
    usage: Usage

    @property
    def executable(self) -> bool:
        """Only a plan may be handed to the runtime for its own validation; nothing here authorizes it."""
        return self.decision == "plan"


# ---- what a model may emit (the planner then validates and completes it) --------------------------

class DraftStep(Contract):
    capability: str = Field(max_length=80)
    input: dict[str, Any]
    depends_on: list[str] = []


class ModelDraft(Contract):
    """The only shape accepted from a model. Unknown keys (approval, customer, constraints, status ...) fail."""
    decision: Literal["plan", "needs_input", "unsupported"]
    steps: list[DraftStep] = Field(default_factory=list, max_length=MAX_STEPS)
    missing_fields: list[str] = Field(default_factory=list, max_length=10)
    questions: list[Question] = Field(default_factory=list, max_length=10)
    conflicts: list[Conflict] = Field(default_factory=list, max_length=10)
    unsupported_reason: UnsupportedCode | None = None
    citations: list[Citation] = Field(default_factory=list, max_length=SNIPPET_LIMIT)
    notices: list[Notice] = Field(default_factory=list, max_length=10)
    summary: str = Field(max_length=300)
