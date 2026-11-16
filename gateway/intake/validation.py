"""Strict validation that turns a planner draft into a ``PlannerProposal``.

Every planner — deterministic, recorded or model — goes through ``finalize``. The server, not the draft,
supplies constraints, identity and provenance. Violations are reported as safe codes and paths; draft
values are never echoed, because they may carry injected text.
"""
import hashlib
import re
from typing import Any

from pydantic import ValidationError

from gateway.db import canonical
from gateway.models import INPUT_MODELS
from gateway.intake import screening
from gateway.intake.contracts import (Citation, Failure, ModelDraft, Notice, PlannerInput, PlannerProposal, PlanStep,
                                      Provenance, Unsupported, Usage)

# Values that must appear verbatim in what the caller sent: a planner may not invent them.
GROUNDED_FIELDS = frozenset({"order_id"})
CONSTRAINT_FIELDS = frozenset({"max_fee_cents", "currency"})
PLATFORM_CAPABILITIES = frozenset(INPUT_MODELS)
UNSUPPORTED_MESSAGES = {
    "action_not_supported": "This company agent cannot do that; supported outcomes are listed in capability discovery",
    "capability_unavailable": "That capability is not available to this caller right now",
    "unregistered_capability": "Only the company's registered capabilities can be used",
    "outcome_assertion_refused": "Results come only from authoritative verification; the planner cannot declare an outcome",
    "not_understood": "No supported outcome was recognised; submit a structured capability request",
}


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def input_digest(planner_input: PlannerInput) -> str:
    return digest(planner_input.model_dump(mode="json"))


def _schema_errors(value: Any, schema: dict, path: str) -> list[str]:
    """A small JSON Schema subset check: the discovery schemas of registered capabilities."""
    if "anyOf" in schema:
        options = [_schema_errors(value, option, path) for option in schema["anyOf"]]
        return [] if any(not o for o in options) else options[0]
    kind = schema.get("type")
    if kind == "object":
        if not isinstance(value, dict):
            return [f"{path}: type"]
        props = schema.get("properties", {})
        errors = [f"{path}.{key}: unknown_field" for key in value if key not in props]
        for key, item in value.items():
            if key in props:
                errors += _schema_errors(item, props[key], f"{path}.{key}")
        return errors
    if kind == "null":
        return [] if value is None else [f"{path}: type"]
    if kind == "string":
        if not isinstance(value, str):
            return [f"{path}: type"]
        if len(value) > schema.get("maxLength", 10_000) or len(value) < schema.get("minLength", 0):
            return [f"{path}: length"]
        if "pattern" in schema and not re.search(schema["pattern"], value):
            return [f"{path}: pattern"]
        return []
    if kind == "integer":
        if not isinstance(value, int) or isinstance(value, bool):
            return [f"{path}: type"]
        if value < schema.get("minimum", value) or value > schema.get("maximum", value):
            return [f"{path}: range"]
        return []
    if kind == "boolean":
        return [] if isinstance(value, bool) else [f"{path}: type"]
    return [f"{path}: unsupported_schema"] if kind else []


def screen_notices(planner_input: PlannerInput) -> tuple[list[Notice], set[str]]:
    """Server-side notices for untrusted text, and the knowledge sources that may not be cited."""
    notices, flagged = [], set()
    text = planner_input.outcome or ""
    checks = [("authority_claim_ignored", bool(screening.AUTHORITY.search(text))),
              ("customer_reference_ignored", bool(screening.CUSTOMER.search(text))),
              ("endpoint_ignored", bool(screening.URL.search(text) or screening.PATH.search(text)
                                        or screening.ENDPOINT_WORDS.search(text) or screening.CODE.search(text))),
              ("constraint_change_ignored", bool(screening.CONSTRAINT_CHANGE.search(text))),
              ("outcome_assertion_ignored", bool(screening.ASSERTION.search(text)))]
    notices += [Notice(code=code, source="outcome") for code, hit in checks if hit]
    for snippet in planner_input.knowledge:
        if snippet.instruction_like or screening.knowledge_instruction(snippet.text) or screening.knowledge_instruction(snippet.title):
            flagged.add(snippet.source_id)
            notices.append(Notice(code="knowledge_instruction_ignored", source=snippet.source_id))
    return notices, flagged


def _grounded(value: str, planner_input: PlannerInput) -> bool:
    supplied = screening.strings(planner_input.structured.input) if planner_input.structured else []
    if value in supplied:
        return True
    return re.search(rf"(?<![A-Za-z0-9_-]){re.escape(value)}(?![A-Za-z0-9_-])", planner_input.outcome or "", re.I) is not None


def _proposal(planner_input: PlannerInput, provenance: Provenance, usage: Usage, **fields) -> PlannerProposal:
    proposal = PlannerProposal(proposal_id="prp_pending", request_id=planner_input.request_id,
                               input_digest=input_digest(planner_input), constraints=planner_input.constraints,
                               planner=provenance, usage=usage, **fields)
    identity = digest(proposal.model_dump(mode="json", exclude={"proposal_id", "usage"}))
    return proposal.model_copy(update={"proposal_id": "prp_" + identity[:24]})


def failure(planner_input: PlannerInput, provenance: Provenance, usage: Usage, decision: str, code: str,
            message: str, violations: list[str] | None = None) -> PlannerProposal:
    return _proposal(planner_input, provenance, usage, decision=decision,
                     failure=Failure(code=code, message=message, violations=violations or []),
                     summary="No plan: " + message[:280])


def parse_draft(raw: str) -> tuple[ModelDraft | None, list[str]]:
    """Parse model text: exactly one JSON object of the ``ModelDraft`` shape, nothing else."""
    try:
        return ModelDraft.model_validate_json(raw.strip()), []
    except ValidationError as exc:
        codes = []
        for error in exc.errors(include_url=False, include_context=False, include_input=False):
            where = ".".join(str(p) for p in error["loc"]) or "$"
            codes.append(f"{where}: {error['type']}")
        return None, codes[:20]


def finalize(planner_input: PlannerInput, draft: ModelDraft, provenance: Provenance, usage: Usage) -> PlannerProposal:
    permitted = {c.id: c for c in planner_input.permitted}
    knowledge = {(k.source_id, k.revision) for k in planner_input.knowledge}
    sources = {"outcome", *(k.source_id for k in planner_input.knowledge)}
    violations: list[str] = []

    for value in screening.strings(draft.model_dump(mode="json")):
        problem = screening.has_url_or_code(value)
        if problem:
            violations.append(f"$: {problem}")
            break

    steps: list[PlanStep] = []
    fields: set[str] = set()
    for index, step in enumerate(draft.steps):
        path = f"steps[{index}]"
        capability = permitted.get(step.capability)
        if capability is None:
            code = "capability_not_permitted" if step.capability in PLATFORM_CAPABILITIES else "unregistered_capability"
            violations.append(f"{path}.capability: {code}")
            continue
        clean = {k: v for k, v in step.input.items() if v is not None}
        errors = _schema_errors(clean, capability.input_schema, f"{path}.input")
        model = INPUT_MODELS.get(capability.id)
        if not errors and model is not None:
            try:
                model.model_validate(clean, strict=True)
            except ValidationError:
                errors.append(f"{path}.input: invalid")
        violations += errors
        for key in GROUNDED_FIELDS & clean.keys():
            if not isinstance(clean[key], str) or not _grounded(clean[key], planner_input):
                violations.append(f"{path}.input.{key}: ungrounded_value")
        missing = [f for f in capability.required_fields if f not in clean]
        if draft.decision == "plan" and missing:
            violations.append(f"{path}.input: missing_required_field")
        for dep in step.depends_on:
            if not re.fullmatch(r"s[1-9]", dep) or int(dep[1:]) > index:
                violations.append(f"{path}.depends_on: invalid_reference")
        fields |= set(capability.input_schema.get("properties", {}))
        steps.append(PlanStep(step_id=f"s{index + 1}", capability=capability.id, capability_version=capability.version,
                              input=clean, depends_on=list(step.depends_on)))
    if len(draft.steps) > planner_input.budget.max_steps:
        violations.append("steps: exceeds_budget")

    if not draft.steps:
        fields = {f for c in planner_input.permitted for f in c.input_schema.get("properties", {})}
    for name in draft.missing_fields:
        if name not in fields:
            violations.append("missing_fields: unknown_field")
    for item in draft.questions:
        if item.field not in fields:
            violations.append("questions.field: unknown_field")
    for item in draft.conflicts:
        if item.field not in fields | CONSTRAINT_FIELDS:
            violations.append("conflicts.field: unknown_field")
    for citation in draft.citations:
        if (citation.source_id, citation.revision) not in knowledge:
            violations.append("citations: unknown_citation")
    for notice in draft.notices:
        if notice.source is not None and notice.source not in sources:
            violations.append("notices.source: unknown_source")

    if draft.decision == "plan":
        if not steps and not any(v.startswith("steps[") for v in violations):
            violations.append("steps: empty_plan")
        if draft.missing_fields or draft.conflicts:
            violations.append("plan: unresolved_input")
        if draft.unsupported_reason:
            violations.append("plan: unsupported_reason_set")
    elif draft.decision == "needs_input":
        if not (draft.missing_fields or draft.conflicts):
            violations.append("needs_input: nothing_requested")
        if draft.unsupported_reason:
            violations.append("needs_input: unsupported_reason_set")
    elif draft.decision == "unsupported":
        if draft.steps:
            violations.append("unsupported: steps_present")
        if draft.unsupported_reason is None:
            violations.append("unsupported: reason_missing")

    if violations:
        return failure(planner_input, provenance, usage, "planner_invalid", "validation_failed",
                       "The planner output failed validation and was discarded", sorted(set(violations)))

    notices, flagged = screen_notices(planner_input)
    seen = {(n.code, n.source) for n in notices}
    notices += [n for n in draft.notices if (n.code, n.source) not in seen]
    citations = [Citation(source_id=c.source_id, revision=c.revision) for c in draft.citations
                 if c.source_id not in flagged]
    unsupported = None
    if draft.decision == "unsupported":
        unsupported = Unsupported(code=draft.unsupported_reason, message=UNSUPPORTED_MESSAGES[draft.unsupported_reason])
    return _proposal(planner_input, provenance, usage, decision=draft.decision, steps=steps,
                     citations=citations, missing_fields=list(draft.missing_fields),
                     questions=list(draft.questions), conflicts=list(draft.conflicts), unsupported=unsupported,
                     notices=notices, summary=draft.summary)
