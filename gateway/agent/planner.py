"""The default planner: a deterministic, model-free fixture behind the ``Planner`` protocol.

It maps an outcome to a bounded step graph from fixed rules. Its output is still treated as
untrusted and validated by ``gateway.agent.validation`` before anything is dispatched. A
configured model planner (bot 10) implements the same protocol.
"""
import re

from gateway.agent.contract import (MissingField, NeedsInputProposal, PlannerInput, PlannerRef, PlanProposal,
                                    ProposedStep, StructuredOutcome, UnsupportedProposal)

ORDER_ID = re.compile(r"\b(ord_[A-Za-z0-9_-]{1,76})\b")
REASON = re.compile(r"\b(?:because|reason:?)\s+(.{1,240}?)[.!?]?\s*$", re.IGNORECASE)
UNSUPPORTED = re.compile(r"\b(refund|chargeback|charge|pay(?:ment)?|money|credit card|card|cancel|exchange)\b",
                         re.IGNORECASE)
RETURN = re.compile(r"\b(return|send (?:it|this|them) back)\b", re.IGNORECASE)
TRACK = re.compile(r"\b(track|where|status|deliver(?:y|ed)?|shipping|arriv)", re.IGNORECASE)
SEARCH = re.compile(r"\b(search|find|looking for|product|buy|show me)\b", re.IGNORECASE)

PROMPTS = {"order_id": "Which order is this about? Give the order id, for example ord_1001.",
           "reason": "Why is the order being returned?"}


class FixturePlanner:
    ref = PlannerRef(id="fixture", version="1", evidence_class="deterministic_fixture")

    def plan(self, request: PlannerInput) -> PlanProposal | NeedsInputProposal | UnsupportedProposal:
        outcome = request.outcome
        if outcome.kind == "structured":
            capability, values = outcome.capability, dict(outcome.input)
        else:
            text = outcome.text
            if UNSUPPORTED.search(text) and not RETURN.search(text) or re.search(r"\brefund\b", text, re.I):
                return UnsupportedProposal(kind="unsupported", reason="Refunds, payments and cancellations are not "
                                           "published capabilities", summary="No registered capability fits")
            values = {}
            if found := ORDER_ID.search(text):
                values["order_id"] = found.group(1)
            if RETURN.search(text):
                capability = "returns.create"
                if found := REASON.search(text):
                    values["reason"] = found.group(1).strip()
            elif TRACK.search(text) or "order_id" in values:
                capability = "orders.track"
            elif SEARCH.search(text):
                capability, values = "products.search", {"query": _query(text)}
            else:
                return UnsupportedProposal(kind="unsupported", reason="The outcome does not match a published "
                                           "capability", summary="No registered capability fits")
        values.update(request.structured)
        values = {k: v for k, v in values.items() if v is not None}
        permitted = {c.id: c for c in request.permitted}
        if capability not in permitted:
            return UnsupportedProposal(kind="unsupported", reason=f"{capability} is not available to this caller",
                                       summary="Capability not permitted")
        normalized = StructuredOutcome(kind="structured", capability=capability, input=values)
        missing = [f for f in permitted[capability].required_fields if f not in values]
        if missing:
            return NeedsInputProposal(kind="needs_input", normalized=normalized, summary="Required details missing",
                                      missing_fields=[MissingField(field=f, prompt=PROMPTS.get(f, f"Provide {f}"),
                                                                   capability=capability) for f in missing])
        citations = [c.citation_id for c in request.knowledge.citations]
        if capability == "products.search":
            steps = [ProposedStep(id="s1_search_products", kind="read", capability=capability, input=values)]
        elif capability == "orders.track":
            steps = [ProposedStep(id="s1_read_order", kind="read", capability=capability, input=values)]
        else:
            order = {"order_id": values["order_id"]}
            steps = [ProposedStep(id="s1_read_order", kind="read", capability="orders.track", input=order),
                     ProposedStep(id="s2_evaluate_return", kind="evaluate", capability=None,
                                  evaluator="return_eligibility@1", input={"order": "$s1_read_order.result.order"},
                                  depends_on=["s1_read_order"]),
                     ProposedStep(id="s3_create_return", kind="write", capability=capability, input=values,
                                  depends_on=["s2_evaluate_return"])]
        return PlanProposal(kind="plan", normalized=normalized, steps=steps, citations=citations,
                            summary=f"{len(steps)}-step plan for {capability}")


def _query(text: str) -> str:
    words = re.sub(r"\b(search|find|looking for|products?|buy|show me|for|a|an|the|i'm|i am|please)\b", " ",
                   text, flags=re.IGNORECASE)
    return " ".join(words.split())[:120]
