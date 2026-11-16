"""The planner-facing subset of bot 14's ``company-agent/v1`` contract (PR #60, ``gateway/agent/contract.py``).

Bot 14's ``Planner`` protocol is the interface and the runtime owns validation. Until #60 merges, the definitions
below are verbatim copies of the types the planner needs (from #60 at 369e481). Once it merges, they are imported
from ``gateway.agent.contract`` instead. Bot 13's ``knowledge-context/v1`` reaches the planner through bot 14's
``KnowledgeContext`` mirror, which ignores extra fields.
"""
from typing import Annotated, Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

try:  # pragma: no cover - exercised once bot 14's contract is on main
    from gateway.agent.contract import (  # noqa: F401
        CONTRACT_VERSION, MAX_PLANNER_CALLS, MAX_STEPS, MAX_TEXT, AgentConstraints, CapabilityId, EvidenceClass,
        ExecutablePolicy, KnowledgeContext, MissingField, NaturalLanguageOutcome, NeedsInputProposal, NoticeCode,
        Outcome, Planner, PlannerAuthority, PlannerBudget, PlannerCapability, PlannerInput, PlannerNotice,
        PlannerProposal, PlannerRef, PlannerUnavailable, PlannerUnavailableCode, PlannerUsage, PlanProposal,
        ProposedStep, RetrievalRequest, SourceRevisionRef, StepKind, StructuredOutcome, UnsupportedProposal)
    from gateway.knowledge.schemas import AuthoritativeLookup  # noqa: F401
    from gateway.knowledge.schemas import Citation as KnowledgeCitation  # noqa: F401
    from gateway.knowledge.schemas import Conflict as KnowledgeConflict  # noqa: F401
    from gateway.knowledge.schemas import NextStep as KnowledgeNextStep  # noqa: F401
    from gateway.knowledge.schemas import Passage as KnowledgePassage  # noqa: F401
except ModuleNotFoundError as missing:
    if missing.name not in ("gateway.agent", "gateway.agent.contract"):
        raise
    CONTRACT_VERSION = "company-agent/v1"


    MAX_STEPS = 8


    MAX_PLANNER_CALLS = 3
    MAX_PROVIDER_CALLS = 16
    MAX_ELAPSED_SECONDS = 86_400


    MAX_TEXT = 1_000


    CapabilityId = Literal["products.search", "orders.track", "returns.create"]


    StepKind = Literal["read", "evaluate", "write"]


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


    class MissingField(_Strict):
        field: str
        prompt: str = Field(description="Specific question for the customer; never a guess")
        capability: CapabilityId | None = None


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


Proposal = PlanProposal | NeedsInputProposal | UnsupportedProposal
EVALUATORS = ("return_eligibility@1",)
