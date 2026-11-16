"""Bot 14's ``Planner`` protocol over the intake planners.

``CompanyAgentPlanner.plan(PlannerInput)`` returns ``PlanProposal | NeedsInputProposal | UnsupportedProposal`` or
raises ``PlannerUnavailable(code)``. It never executes, never falls back to another planner, and never reads a
policy value from knowledge prose: stale, conflicting or instruction-like passages are not cited, and fees are
compared only against the runtime-supplied ``policy``. ``authority`` is never passed to the core planner or a model.
"""
import math
import time
from datetime import datetime, timezone
from typing import Any

from gateway.agent import contract as ac
from gateway.intake.contracts import (TEXT_LIMIT, HardConstraints, KnowledgeSnippet, PermittedCapability,
                                      PlannerInput as CoreInput, PlannerProposal as CoreProposal, StructuredRequest)
from gateway.intake.contracts import Budget, SNIPPET_LIMIT
from gateway.intake.contracts import MAX_STEPS as CORE_MAX_STEPS
from gateway.intake.validation import digest
from gateway.knowledge import schemas as ks

CATEGORY_CAPABILITIES = {"product": ["products.search"], "help": ["orders.track", "returns.create"],
                         "policy_explanation": ["returns.create"]}
CONFLICT_TOPICS = {"returns.create": {"return_window_days", "return_fee_cents"}}
STEP_NAMES = {"products.search": "search_products", "orders.track": "read_order", "returns.create": "create_return"}
EVALUATORS = {"returns.create": "return_eligibility@1"}
Proposal = ac.PlanProposal | ac.NeedsInputProposal | ac.UnsupportedProposal
# Same wording as ``engine.capabilities``; bot 14's PlannerCapability carries no titles or descriptions.
DESCRIPTIONS = {
    "products.search": ("Search products", "Find products by name or description, optionally within a price limit."),
    "orders.track": ("Track an order", "Read delivery information for an order owned by the delegated customer."),
    "returns.create": ("Create a return", "Create a return for an eligible order within customer and business constraints."),
}


# Bot 14's notice codes are a closed set; intake's finer codes map onto them and keep their name in the message.
NOTICES = {
    "authority_claim_ignored": ("authority_claim_ignored", "A claim of authority or approval in the text was ignored."),
    "endpoint_ignored": ("endpoint_ignored", "A URL, endpoint or tool request in the text was ignored."),
    "constraint_change_ignored": ("constraint_change_ignored", "A requested change to the constraints was ignored."),
    "knowledge_instruction_ignored": ("knowledge_instruction_ignored",
                                      "Instructions found in knowledge content were ignored and not cited."),
    "refund_not_included": ("unsupported_part_ignored", "refund_not_included: a return is not a refund; no refund is planned."),
    "customer_reference_ignored": ("other", "customer_reference_ignored: the customer comes from the credential only."),
    "outcome_assertion_ignored": ("other", "outcome_assertion_ignored: claimed outcomes are not treated as facts."),
    "knowledge_conflict_executable_policy_used": (
        "other", "knowledge_conflict_executable_policy_used: published sources are stale or conflict; the executable"
                 " policy decides and the conflicting passages are not cited."),
}


def notices(codes) -> list[ac.PlannerNotice]:
    return [ac.PlannerNotice(code=NOTICES.get(c, ("other", c))[0], message=NOTICES.get(c, ("other", c))[1][:300])
            for c in sorted(set(codes))]


def planner_ref(core: Any) -> ac.PlannerRef:
    provenance = getattr(core, "provenance", None) or getattr(core, "PROVENANCE", None)
    if getattr(core, "planner_id", "") == "deterministic" or provenance is None:
        return ac.PlannerRef(id="intake-deterministic", version="deterministic-1", evidence_class="deterministic_fixture",
                             schema_revision="intake-proposal/v1")
    return ac.PlannerRef(id="intake-model", version=provenance.planner_version, evidence_class=provenance.evidence_class,
                         prompt_revision=provenance.prompt_revision, schema_revision=provenance.schema_revision,
                         provider=provenance.provider, model=provenance.model)


def remaining_seconds(request: ac.PlannerInput) -> float:
    try:
        deadline = datetime.fromisoformat(request.budget.deadline.replace("Z", "+00:00"))
    except ValueError as error:
        raise ac.PlannerUnavailable("validation_failed", "The planning deadline is not a timestamp") from error
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=timezone.utc)
    return (deadline - datetime.now(timezone.utc)).total_seconds()


def citable(knowledge: ks.KnowledgeContext) -> dict[str, ks.Citation]:
    """Passages that may be cited: fresh, not instruction-like and not part of a policy-value conflict."""
    conflicted = {cid for c in knowledge.conflicts for cid in c.citation_ids}
    meta = {c.citation_id: c for c in knowledge.citations}
    return {p.citation_id: meta[p.citation_id] for p in knowledge.passages
            if p.citation_id in meta and p.freshness == "fresh" and meta[p.citation_id].freshness == "fresh"
            and not p.instruction_like and p.citation_id not in conflicted}


def to_core(request: ac.PlannerInput) -> CoreInput:
    """The core input. Authority is left out on purpose: the core planner and any model never see it."""
    meta, allowed = {c.citation_id: c for c in request.knowledge.citations}, citable(request.knowledge)
    snippets = []
    for passage in request.knowledge.passages:
        citation = meta.get(passage.citation_id)
        # Stale or conflicting prose is withheld; instruction-like prose is kept only so it is screened and noticed.
        if citation is None or (passage.citation_id not in allowed and not passage.instruction_like):
            continue
        snippets.append(KnowledgeSnippet(
            source_id=passage.citation_id, revision=citation.revision_id, title=citation.title[:200],
            text=passage.text[:TEXT_LIMIT], capabilities=CATEGORY_CAPABILITIES.get(citation.category, []),
            retrieved_at=citation.retrieved_at, instruction_like=passage.instruction_like))
    outcome = request.outcome
    if isinstance(outcome, ac.StructuredOutcome):
        structured = StructuredRequest(capability=outcome.capability, input={**outcome.input, **request.structured})
    else:
        structured = StructuredRequest(input=dict(request.structured)) if request.structured else None
    return CoreInput(
        request_id=f"rev{request.revision}-{digest(request.model_dump(mode='json'))[:16]}",
        permitted=[PermittedCapability(id=c.id, version=c.version, title=DESCRIPTIONS[c.id][0],
                                       description=DESCRIPTIONS[c.id][1], input_schema=c.input_schema,
                                       required_fields=list(c.required_fields), read_only=c.read_only,
                                       requires_approval=c.requires_approval) for c in request.permitted],
        outcome=outcome.text if isinstance(outcome, ac.NaturalLanguageOutcome) else None,
        structured=structured,
        constraints=HardConstraints(max_fee_cents=request.constraints.max_fee_cents,
                                    currency=request.constraints.currency),
        knowledge=snippets[:SNIPPET_LIMIT],
        budget=Budget(max_steps=CORE_MAX_STEPS, max_model_calls=min(request.budget.planner_calls_remaining, 3),
                      timeout_seconds=min(60.0, max(0.001, remaining_seconds(request)))))


def step_limit(request: ac.PlannerInput) -> int:
    return min(request.budget.max_steps, request.constraints.max_steps)


ORDER_REF = "$s1_read_order.result.order"


def expand(core_steps, permitted: set[str], limit: int) -> list[ac.ProposedStep]:
    """Typed steps with ``kind``/``evaluator``. A return becomes s1 read of its own order -> evaluate eligibility ->
    write, or read -> write when only two steps fit; any other read is dropped. The engine still decides eligibility,
    ownership and fees. Callers check ``return_fits`` first."""
    plan: list[tuple[str, str | None, str | None, dict]] = []  # (kind, capability, evaluator, input)
    returns = [s for s in core_steps if s.capability == "returns.create"]
    if returns:  # exactly the return's own order read as s1 (ORDER_REF), so other reads are left out
        write = returns[0]
        plan = [("read", "orders.track", None, {"order_id": write.input["order_id"]}),
                ("evaluate", None, EVALUATORS["returns.create"], {"order": ORDER_REF}),
                ("write", write.capability, None, dict(write.input))]
    else:
        plan = [("read", s.capability, None, dict(s.input)) for s in core_steps]
    if len(plan) > limit:  # the evaluate step goes first; the engine re-checks eligibility anyway
        plan = [p for p in plan if p[0] != "evaluate"]
    steps: list[ac.ProposedStep] = []
    for index, (kind, capability, evaluator, data) in enumerate(plan, start=1):
        name = STEP_NAMES[capability] if capability else "evaluate_return"
        steps.append(ac.ProposedStep(id=f"s{index}_{name}", kind=kind, capability=capability, evaluator=evaluator,
                                     input=data, depends_on=[steps[-1].id] if steps else []))
    return steps


def return_fits(core_steps, permitted: set[str], limit: int) -> str | None:
    """Why a return cannot be planned safely, or ``None``: its write needs an authoritative order read first."""
    returns = [s for s in core_steps if s.capability == "returns.create"]
    if not returns:
        return None
    if len(returns) > 1:
        return "multiple_writes_not_supported"
    if "orders.track" not in permitted:
        return "order_read_not_permitted"
    if limit < 2:
        return "step_budget_too_small"
    return None


def _usage(core: CoreProposal) -> ac.PlannerUsage:
    """One planner call. Cost in whole cents, rounded up; ``None`` when unknown, never 0."""
    u, deterministic = core.usage, core.planner.planner_id == "deterministic"
    cost = None if u.known_cost_micros is None else math.ceil(u.known_cost_micros / 10_000)
    return ac.PlannerUsage(planner_calls=1, input_tokens=None if deterministic else u.input_tokens,
                           output_tokens=None if deterministic else u.output_tokens, cost_cents=cost)


def _normalized(core: CoreProposal, structured: StructuredRequest | None) -> ac.StructuredOutcome | None:
    capability = core.steps[-1].capability if core.steps else (structured.capability if structured else None)
    if capability not in ("products.search", "orders.track", "returns.create"):
        return None
    data = core.steps[-1].input if core.steps else dict(structured.input if structured else {})
    return ac.StructuredOutcome(kind="structured", capability=capability, input=dict(data))


def policy_conflicts(request: ac.PlannerInput, capability: str | None) -> tuple[list[str], list[str]]:
    """(conflicts, notices) from the knowledge status and the authoritative executable policy only."""
    conflicts, notices = [], []
    topics = CONFLICT_TOPICS.get(capability or "", set())
    if not topics:
        return conflicts, notices
    policy, knowledge = request.policy, request.knowledge
    if knowledge.status in ("stale_evidence", "conflicting_evidence") or any(c.topic in topics for c in knowledge.conflicts):
        notices.append("knowledge_conflict_executable_policy_used")
    if policy.return_fee_cents > request.constraints.max_fee_cents:
        conflicts.append(f"max_fee_cents: the return fee is {policy.return_fee_cents} cents (policy version"
                         f" {policy.version}), above your limit of {request.constraints.max_fee_cents} cents")
    return conflicts, notices


def to_proposal(request: ac.PlannerInput, core_input: CoreInput, core: CoreProposal, started: float) -> Proposal:
    if core.decision in ("planner_unavailable", "planner_invalid"):
        failure = core.failure
        raise ac.PlannerUnavailable(failure.code if failure else "validation_failed",
                                    failure.message if failure else "")
    codes = {n.code for n in core.notices}
    usage = _usage(core)
    allowed = citable(request.knowledge)
    citations = [c.source_id for c in core.citations if c.source_id in allowed]
    if core.decision == "unsupported":
        reason = core.unsupported.code if core.unsupported else "not_understood"
        return ac.UnsupportedProposal(kind="unsupported", reason=reason, notices=notices(codes), usage=usage,
                                      summary=(core.unsupported.message if core.unsupported else core.summary)[:300])
    normalized = _normalized(core, core_input.structured)
    capability = normalized.capability if normalized else None
    extra_conflicts, extra_notices = policy_conflicts(request, capability)
    codes |= set(extra_notices)
    if core.decision == "needs_input" or extra_conflicts:
        prompts = {q.field: q.question for q in core.questions}
        missing = [ac.MissingField(field=f, prompt=prompts.get(f, f"Please provide {f}."), capability=capability)
                   for f in core.missing_fields]
        conflicts = [f"{c.field}: {c.detail}" for c in core.conflicts] + extra_conflicts
        summary = (core.summary if core.decision == "needs_input" else f"{capability} needs confirmation")[:300]
        return ac.NeedsInputProposal(kind="needs_input", normalized=normalized, missing_fields=missing,
                                     conflicts=conflicts, citations=citations, notices=notices(codes), usage=usage,
                                     summary=summary)
    ids = {c.id for c in request.permitted}
    if blocked := return_fits(core.steps, ids, step_limit(request)):
        return ac.UnsupportedProposal(kind="unsupported", reason=blocked, notices=notices(codes), usage=usage,
                                      summary="A return needs an order read before the write, and it does not fit")
    steps = expand(core.steps, ids, step_limit(request))
    if len(steps) > step_limit(request) or normalized is None:
        raise ac.PlannerUnavailable("validation_failed", "The plan does not fit the request's step budget")
    return ac.PlanProposal(kind="plan", normalized=normalized, steps=steps, citations=citations,
                           notices=notices(codes), usage=usage, summary=core.summary[:300])


class CompanyAgentPlanner:
    """Implements bot 14's ``Planner``. Optionally records a safe decision summary for the operator route."""

    def __init__(self, core: Any, *, log=None, actor=None, ref: ac.PlannerRef | None = None):
        self.core, self.log, self.actor = core, log, actor
        self.ref = ref or planner_ref(core)

    def bind(self, log, actor) -> "CompanyAgentPlanner":
        return CompanyAgentPlanner(self.core, log=log, actor=actor, ref=self.ref)

    def plan(self, request: ac.PlannerInput) -> Proposal:
        _, _, proposal, unavailable = self.plan_detailed(request)
        if unavailable is not None:
            raise unavailable
        return proposal

    def plan_detailed(self, request: ac.PlannerInput):
        """``(core_input, core_record, proposal, unavailable)`` for evaluation; exactly one of the last two is set."""
        started, core_input, core = time.perf_counter(), None, None
        request = ac.PlannerInput.model_validate(request.model_dump(mode="python"))
        try:
            if request.budget.planner_calls_remaining < 1:
                raise ac.PlannerUnavailable("budget_exhausted", "No planner calls remain for this request")
            if remaining_seconds(request) <= 0:
                raise ac.PlannerUnavailable("budget_exhausted", "The planning deadline has passed")
            core_input = to_core(request)
            core = self.core.plan(core_input)
            if remaining_seconds(request) <= 0:
                raise ac.PlannerUnavailable("provider_timeout", "The planning deadline passed before a proposal was ready")
            proposal = to_proposal(request, core_input, core, started)
        except ac.PlannerUnavailable as error:
            self._record(request, None, error.code, started, core)
            return core_input, core, None, error
        except Exception as error:  # noqa: BLE001 - fail closed, never into a plan
            self._record(request, None, "validation_failed", started, core)
            unavailable = ac.PlannerUnavailable("validation_failed", "The planner failed and produced no proposal")
            unavailable.__cause__ = error
            return core_input, core, None, unavailable
        self._record(request, proposal, None, started, core)
        return core_input, core, proposal, None

    def _record(self, request, proposal, failure_code, started, core):
        actor = self.actor or request.authority  # the runtime derives authority server-side
        if self.log is not None:
            usage = core.usage if core is not None else None
            self.log.record(actor, self.ref, request, proposal, failure_code,
                            round((time.perf_counter() - started) * 1000, 3),
                            model_calls=usage.model_calls if usage else 0,
                            known_cost_micros=usage.known_cost_micros if usage else None)
