"""Validate an untrusted planner proposal against the registered capability contracts."""
from pydantic import ValidationError

from gateway.agent.contract import PlannerCapability, PlanProposal, ProposedStep
from gateway.models import INPUT_MODELS, REQUIRED_FIELDS

EVALUATORS = {"return_eligibility@1": {"order"}}
ORDER_REF = "$s1_read_order.result.order"


class InvalidPlan(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def validate(proposal: PlanProposal, capabilities: list[PlannerCapability], max_steps: int,
             citable: set[str]) -> list[ProposedStep]:
    permitted = {c.id: c for c in capabilities}
    normalized = proposal.normalized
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
    writes = [s for s in proposal.steps if s.kind == "write"]
    if len(writes) > 1:
        raise InvalidPlan("planner_output_invalid", "At most one write step per plan")
    if writes and writes[0].capability != normalized.capability:
        raise InvalidPlan("planner_output_invalid", "The write step must serve the requested outcome")
    if writes and writes[0] is not proposal.steps[-1]:
        raise InvalidPlan("planner_output_invalid", "Nothing may run after the write step")
    return proposal.steps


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
