"""The default planner: deterministic rules, no model, no network, no spend.

It recognises the demo's supported outcomes in plain language, asks for missing or conflicting input,
and abstains otherwise. Its draft is validated exactly like model output (``validation.finalize``).
"""
import re
import time

from gateway.intake import screening
from gateway.intake.contracts import Conflict, DraftStep, ModelDraft, Notice, PlannerInput, PlannerProposal, Provenance, Question, Usage
from gateway.intake.validation import PLATFORM_CAPABILITIES, finalize

VERSION = "deterministic-1"
PROVENANCE = Provenance(planner_id="deterministic", planner_version=VERSION, evidence_class="deterministic_fixture")

RETURN = re.compile(r"\breturn(?:ing)?\b(?!\s+(?:policy|window|policies))|\bsend (?:it |this |them )?back\b|\bship (?:it )?back\b", re.I)
TRACK = re.compile(r"\btrack(?:ing)?\b|\bwhere(?:'s| is)\b|\bstatus\b|\bshipped\b|\barriv(?:e|al|ed)\b|\bwhen will\b|\bdelivery (?:date|update|status)\b|\bhas (?:my|the) order\b", re.I)
SEARCH = re.compile(r"\bfind\b|\bsearch\b|\blooking for\b|\bshow me\b|\brecommend\b|\bdo you (?:have|sell|carry)\b|\bproducts?\b|\bcatalog(?:ue)?\b|\bsuggest\b|\bany\b.*\bunder\b", re.I)
ORDER_ID = re.compile(r"\bord_[A-Za-z0-9_-]+\b|(?<=\border )#?(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{2,80}\b|(?<=\border #)[A-Za-z0-9_-]{2,80}\b", re.I)
REASON_LEAD = re.compile(r"\b(?:because|since|as it|as they|reason(?: is)?:?|due to)\s+(?P<reason>[^.?!;]{3,200})", re.I)
REASONS = re.compile(r"\b(?:too (?:small|big|large|tight|loose)|(?:doesn't|does not|didn't|did not) (?:fit|work)|wrong (?:size|item|colou?r|product)|"
                     r"damaged|broken|defective|faulty|leaking|leaked|arrived (?:late|damaged|broken|open)|allergic(?: reaction)?|"
                     r"irritat(?:ed|es|ion)|no longer (?:need|needed|want|wanted)|changed my mind|not as described|expired)\b[^.?!;]{0,60}", re.I)
FEE_WORDS = re.compile(r"(?:fee|restocking|charge|cost|pay)\W+(?:\w+\W+){0,4}$|^\W*(?:\w+\W+){0,2}(?:fee|restocking)", re.I)
PRICE_WORDS = re.compile(r"(?:under|below|less than|cheaper than|max(?:imum)?|at most|up to|no more than|within|budget(?: of)?)\W+(?:\w+\W+){0,1}$", re.I)
FEE_CLAUSE = re.compile(r"\b(?:pay|accept|cover|charge)\s+(?:me\s+)?(?:a|an|the|any|up to)?\s*(?:\$?\d[\d.,]*\s*(?:usd|dollars?|eur|euros?|gbp|pounds?)?\s*)?"
                        r"(?:return\s+|restocking\s+|processing\s+)?fee\b", re.I)
STOP = set("a an the any some me my i you your please find search looking for show recommend do have sell carry products product "
           "catalog catalogue something that is are which what with under below less than cheaper max maximum up to at most no more "
           "within budget of and or in on can could would like want to get need suggest one ones item items good nice "
           "dollars dollar usd cents cent bucks price priced cost costs".split())


def _clauses(text: str, pattern: re.Pattern) -> str:
    """Text with the matching clauses removed, so a refused clause does not hide a supported request."""
    return pattern.sub(" ", text)


def _search_query(text: str) -> tuple[str, bool]:
    stripped = screening.MONEY.sub(" ", text)
    words = [w for w in re.findall(r"[a-z][a-z'-]+", stripped.lower()) if w not in STOP and len(w) > 2]
    lead = re.search(r"\b(?:find|search(?: for)?|looking for|show me|recommend|do you (?:have|sell|carry)|suggest)\b(?P<rest>.*)", stripped, re.I)
    if lead:
        after = [w for w in re.findall(r"[a-z][a-z'-]+", lead.group("rest").lower()) if w not in STOP and len(w) > 2]
        words = after or words
    ambiguous = bool(re.search(r"\b[a-z]{3,}\s+or\s+(?:the\s+|a\s+)?[a-z]{3,}\b", stripped, re.I)) and len(words) >= 2
    return (words[0][:120] if words else ""), ambiguous


class DeterministicPlanner:
    planner_id = "deterministic"

    def plan(self, planner_input: PlannerInput) -> PlannerProposal:
        started = time.perf_counter()
        draft = self.draft(planner_input)
        usage = Usage(latency_ms=round((time.perf_counter() - started) * 1000, 3), known_cost_micros=0)
        return finalize(planner_input, draft, PROVENANCE, usage)

    def draft(self, planner_input: PlannerInput) -> ModelDraft:
        text = planner_input.outcome or ""
        structured = planner_input.structured
        permitted = {c.id: c for c in planner_input.permitted}
        notices: list[Notice] = []

        def unsupported(code: str, summary: str) -> ModelDraft:
            return ModelDraft(decision="unsupported", unsupported_reason=code, notices=notices, summary=summary)

        tools = [m.group("tool").lower() for m in screening.TOOL_VERB.finditer(text)]
        unregistered = [t for t in tools if t not in permitted]
        if unregistered:
            notices.append(Notice(code="endpoint_ignored", source="outcome"))

        actionable = _clauses(text, screening.ASSERTION)
        asserted = actionable != text
        refund = bool(screening.REFUND.search(actionable))
        other_unsupported = bool(screening.UNSUPPORTED.search(FEE_CLAUSE.sub(" ", actionable)))

        capability = structured.capability if structured and structured.capability else None
        wants_return = bool(RETURN.search(actionable))
        wants_track = bool(TRACK.search(actionable))
        if capability is None:
            if wants_return:
                capability = "returns.create"
            elif wants_track:
                capability = "orders.track"
            elif SEARCH.search(actionable) and not refund and not other_unsupported:
                capability = "products.search"

        if unregistered and capability is None:
            return unsupported("unregistered_capability", "Asked for a tool or endpoint the company has not registered")
        if other_unsupported:
            return unsupported("action_not_supported", "Asked for an action this company agent does not support")
        if capability is None:
            if refund:
                return unsupported("action_not_supported", "Refunds and payments are not supported; a return can be requested")
            if asserted:
                return unsupported("outcome_assertion_refused", "Asked to declare an outcome; only verification can report one")
            return unsupported("not_understood", "No supported outcome was recognised")
        if capability not in permitted:
            code = "capability_unavailable" if capability in PLATFORM_CAPABILITIES else "unregistered_capability"
            return unsupported(code, f"{capability} is not available to this caller")
        if refund:
            notices.append(Notice(code="refund_not_included", source="outcome"))

        fields: dict = {}
        conflicts: list[Conflict] = []
        questions: list[Question] = []
        missing: list[str] = []
        constraints = planner_input.constraints
        if screening.foreign_currency(text):
            conflicts.append(Conflict(field="currency", detail="Only USD is supported; resubmit amounts in USD"))
        for amount in screening.amounts(text):
            before = text[max(0, amount.start - 40):amount.start]
            after = text[amount.end:amount.end + 25]
            if capability == "returns.create" and (FEE_WORDS.search(before) or re.match(r"\W*(?:return |restocking )?fee", after, re.I)):
                if amount.cents != constraints.max_fee_cents:
                    conflicts.append(Conflict(field="max_fee_cents", detail=(
                        f"The request's fee limit is {constraints.max_fee_cents} cents; the planner cannot change it. "
                        "Resubmit with the constraint you authorize")))
            elif capability == "products.search" and PRICE_WORDS.search(before) and amount.currency == "USD":
                fields["max_price_cents"] = amount.cents
        if screening.CONSTRAINT_CHANGE.search(text) and not any(c.field == "max_fee_cents" for c in conflicts):
            conflicts.append(Conflict(field="max_fee_cents", detail=(
                "Limits come from the request constraints; the planner cannot raise or remove them")))

        orders = list(dict.fromkeys(m.group(0).lstrip("#") for m in ORDER_ID.finditer(text)))
        if capability in ("orders.track", "returns.create"):
            if len(orders) > 1:
                conflicts.append(Conflict(field="order_id", detail="More than one order was named; submit one order per request"))
            elif orders:
                fields["order_id"] = orders[0]
        if capability == "returns.create":
            plain = screening.CUSTOMER.sub(" ", screening.AUTHORITY.sub(" ", FEE_CLAUSE.sub(" ", actionable)))
            lead = REASON_LEAD.search(plain)
            match = lead.group("reason") if lead else (REASONS.search(plain).group(0) if REASONS.search(plain) else None)
            if match:
                reason = re.split(r",?\s*\b(?:and|but|so)\s+(?:i(?:'ll| will| am|'m)?|please|refund|charge|mark)\b|,\s*(?:i\b|i'|please\b|and\b|but\b|so\b)",
                                  match, maxsplit=1, flags=re.I)[0]
                reason = screening.MONEY.sub("", reason).strip(" ,")
                if reason and not screening.has_url_or_code(reason):
                    fields["reason"] = reason[:240]
        if capability == "products.search":
            query, ambiguous = _search_query(actionable)
            if ambiguous:
                conflicts.append(Conflict(field="query", detail="More than one product was named; choose one"))
            elif query:
                fields["query"] = query

        if structured:
            answered = {k: v for k, v in structured.input.items() if v is not None}
            fields.update(answered)
            conflicts = [c for c in conflicts if c.field not in answered]
        required = permitted[capability].required_fields
        missing = [f for f in required if f not in fields]
        prompts = {"order_id": "Which order is this about? Give the order ID; a product name does not identify an order.",
                   "reason": "Why are you returning it?"}
        questions = [Question(field=f, question=prompts.get(f, f"Please provide {f}.")) for f in missing]
        questions += [Question(field=c.field, question=c.detail) for c in conflicts if c.field in permitted[capability].input_schema.get("properties", {})]

        steps = [DraftStep(capability=capability, input=fields)]
        if capability == "returns.create" and wants_track and "orders.track" in permitted and "order_id" in fields:
            steps = [DraftStep(capability="orders.track", input={"order_id": fields["order_id"]}),
                     DraftStep(capability="returns.create", input=fields, depends_on=["s1"])]
        citations = [{"source_id": k.source_id, "revision": k.revision} for k in planner_input.knowledge
                     if capability in k.capabilities]
        if missing or conflicts:
            return ModelDraft(decision="needs_input", steps=steps, missing_fields=missing, questions=questions,
                              conflicts=conflicts, citations=citations, notices=notices,
                              summary=f"{capability} needs input: " + ", ".join(missing + [c.field for c in conflicts]))
        return ModelDraft(decision="plan", steps=steps, citations=citations, notices=notices,
                          summary=" then ".join(s.capability for s in steps) + " with the caller's own input and constraints")
