"""Validate an untrusted planner proposal against the registered capability contracts."""
from pydantic import ValidationError

from gateway.agent.contract import PlannerCapability, PlanProposal, ProposedStep
from gateway.models import INPUT_MODELS, REQUIRED_FIELDS

EVALUATORS = {"return_eligibility@1": {"order"}}
ORDER_REF = "$s1_read_order.result.order"
MAX_WRITES_WITHOUT_FEE_SPLIT = 1


class InvalidPlan(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def validate(proposal: PlanProposal, capabilities: list[PlannerCapability], max_steps: int,
             citable: set[str], *, outcome: dict, answers: dict) -> list[ProposedStep]:
    permitted = {c.id: c for c in capabilities}
    normalized = proposal.normalized
    bind_to_customer(normalized, outcome, answers)
    if normalized.capability not in permitted:
        raise InvalidPlan("capability_not_permitted", f"{normalized.capability} is not available to this caller")
    if len(proposal.steps) > max_steps:
        raise InvalidPlan("budget_exceeded", f"The plan needs {len(proposal.steps)} steps; the limit is {max_steps}")
    if unknown := set(proposal.citations) - citable:
        raise InvalidPlan("planner_output_invalid", f"Unknown citation {sorted(unknown)[0]}")
    target = normalized.input.get("order_id")
    seen: dict[str, ProposedStep] = {}
    for step in proposal.steps:
        if step.id in seen:
            raise InvalidPlan("planner_output_invalid", f"Duplicate step id {step.id}")
        if missing := [d for d in step.depends_on if d not in seen]:
            raise InvalidPlan("planner_output_invalid", f"{step.id} depends on unknown or later step {missing[0]}")
        if step.kind == "evaluate":
            _evaluate(step, seen)
        else:
            _capability_step(step, permitted, target, seen)
        seen[step.id] = step
    served = [s for s in proposal.steps if s.kind != "evaluate"]
    if not served or served[-1].capability != normalized.capability:
        raise InvalidPlan("planner_output_invalid", "The plan must end with the requested capability")
    if served[-1].kind == "write" and served[-1].input != {k: v for k, v in normalized.input.items() if v is not None}:
        raise InvalidPlan("planner_output_invalid", "The write step must use exactly the customer's input")
    writes = [s for s in proposal.steps if s.kind == "write"]
    if len(writes) > MAX_WRITES_WITHOUT_FEE_SPLIT:
        # Each engine write is checked against the whole max_fee_cents. Until the runtime passes each
        # write only the remaining total (ceiling minus fees already planned), a second write could
        # spend the ceiling again, so such plans are refused before any dispatch.
        raise InvalidPlan("planner_output_invalid", "Plans with more than one write are not supported: the fee "
                          "ceiling is not split as a remaining total across writes")
    if writes and writes[0].capability != normalized.capability:
        raise InvalidPlan("planner_output_invalid", "The write step must serve the requested outcome")
    if writes and writes[0] is not proposal.steps[-1]:
        raise InvalidPlan("planner_output_invalid", "Nothing may run after the write step")
    return proposal.steps


def bind_to_customer(normalized, outcome: dict, answers: dict) -> None:
    """The planner interprets; it cannot substitute what the customer asked for or said."""
    try:
        INPUT_MODELS[normalized.capability].model_validate(normalized.input)
    except ValidationError:
        raise InvalidPlan("planner_output_invalid", "The normalized input does not match the capability") from None
    supplied = {k: v for k, v in answers.items() if v is not None}
    if outcome["kind"] == "structured":
        if normalized.capability != outcome["capability"]:
            raise InvalidPlan("planner_output_invalid", "The plan changes the requested capability")
        supplied = {**{k: v for k, v in outcome["input"].items() if v is not None}, **supplied}
    for key, value in supplied.items():
        if normalized.input.get(key) != value:
            raise InvalidPlan("planner_output_invalid", f"The plan changes the customer's {key}")
    order = normalized.input.get("order_id")
    if order is not None and outcome["kind"] == "natural_language" and order != supplied.get("order_id") \
            and order not in outcome["text"]:
        raise InvalidPlan("planner_output_invalid", "The plan names an order the customer did not mention")


def _evaluate(step, seen):
    if step.capability is not None or step.evaluator not in EVALUATORS:
        raise InvalidPlan("planner_output_invalid", f"{step.id} names an unregistered evaluator")
    if step.input != {"order": ORDER_REF} or "s1_read_order" not in step.depends_on:
        raise InvalidPlan("planner_output_invalid", f"{step.id} must evaluate the order read by s1_read_order")
    if seen["s1_read_order"].capability != "orders.track":
        raise InvalidPlan("planner_output_invalid", f"{step.id} must evaluate an orders.track read")


def _capability_step(step, permitted, target, seen):
    if step.evaluator is not None or step.capability not in permitted:
        raise InvalidPlan("planner_output_invalid", f"{step.id} names an unregistered or unpermitted capability")
    spec = permitted[step.capability]
    if spec.read_only != (step.kind == "read"):
        raise InvalidPlan("planner_output_invalid", f"{step.id} is a {step.kind} step for {step.capability}")
    try:
        values = INPUT_MODELS[step.capability].model_validate(step.input).model_dump(exclude_none=True)
    except ValidationError:
        raise InvalidPlan("planner_output_invalid", f"{step.id} input does not match {step.capability}") from None
    if any(f not in values for f in REQUIRED_FIELDS[step.capability]):
        raise InvalidPlan("planner_output_invalid", f"{step.id} input is incomplete")
    if "order_id" in values and values["order_id"] != target:
        raise InvalidPlan("planner_output_invalid", f"{step.id} targets a different order than the request")
    if step.kind == "write":
        reads = _ancestors(step, seen)
        if not any(seen[a].kind == "read" and seen[a].capability == "orders.track" for a in reads):
            raise InvalidPlan("planner_output_invalid", "A write step must depend on an authoritative order read")


def _ancestors(step, seen):
    out, todo = set(), list(step.depends_on)
    while todo:
        current = todo.pop()
        if current not in out:
            out.add(current)
            todo.extend(seen[current].depends_on)
    return out
