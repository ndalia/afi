"""Read-only, human-readable projections of the intent ledger."""

SIMULATED_NOTICE = "Simulated: fixture/test provider data. No real customer, order or money was involved."
POLICY_REASONS = {
    "return_window_closed": "The order is outside the business return window",
    "operator_denied": "The business operator declined this plan",
    "customer_withdrew": "The customer withdrew the request before the business approved it",
    "resource_not_accessible": "The order is unavailable to this customer",
    "delegation_revoked": "The customer's original delegation is no longer authorized",
    "approval_mismatch": "The approval no longer matches the plan; submit a new request",
    "approval_expired": "The approval expired; request a fresh plan",
    "plan_changed": "The approved plan changed; submit a new request",
    "policy_changed": "The business policy changed after planning; submit a new request under the current policy",
    "fee_constraint_exceeded": "The return fee exceeds the customer's authorized maximum",
    "order_not_delivered": "The order has not been confirmed delivered and is not eligible for a return",
    "provider_evidence_invalid": "The company's delivery evidence cannot be used to establish eligibility",
    "return_already_exists": "A return already exists for this order",
    "connector_unavailable": "The company has no usable connector to create and verify this return",
    "order_operation_unresolved": "An earlier operation on this order is unresolved; reconcile it before planning another",
}
APPROVAL_DENIALS = frozenset({
    "operator_denied",
    "customer_withdrew",
    "approval_mismatch",
    "approval_expired",
    "plan_changed",
    "policy_changed",
})
EVENT_SENTENCES = {
    "intent.received": "The gateway received the request.",
    "authorization.allowed": "Customer access and capability authorization were checked.",
    "input.required": "More information is needed to continue.",
    "plan.created": "The gateway prepared the return terms.",
    "approval.required": "The plan was sent for operator approval.",
    "approval.granted": "The operator approved the exact plan.",
    "approval.denied": "The operator declined the plan.",
    "approval.withdrawn": "The customer withdrew the plan before the operator decided.",
    "operation.prepared": "The gateway recorded the operation before dispatch.",
    "operation.verified": "The company's system confirmed the return.",
    "verification.required": "The provider outcome needs verification; no write will be resent.",
    "verification.pending": "The company has not yet confirmed the outcome.",
    "verification.mismatch": "The company evidence did not match the requested return.",
    "cache.hit": "Previously authorized, cached company data was used.",
    "cache.miss": "Fresh company data was requested.",
    "intent.succeeded": "The request completed with supporting evidence.",
    "operation.failed": "The operation failed; success was not confirmed.",
}


def _last_event(events, types):
    for event in reversed(events):
        if event["type"] in types:
            return event
    return None


def _denial_reason(denial):
    return POLICY_REASONS.get(denial.get("code"), denial.get("message"))


def _outcome(doc, confirmed):
    outcome = {
        "succeeded": "completed",
        "denied": "denied",
        "pending_approval": "awaiting_approval",
        "needs_input": "needs_input",
        "failed": "failed",
    }.get(doc["status"], "unresolved")
    if outcome == "completed" and not confirmed:
        return "unresolved"
    return outcome


def _title(doc):
    if doc["capability"] == "products.search":
        return "Product search"
    title = "Order tracking"
    order_prefix = " for "
    if doc["capability"] == "returns.create":
        title = "Return request"
        order_prefix = " for order "
    order_id = doc["input"].get("order_id")
    return title + order_prefix + order_id if order_id else title


def _headline(outcome, write, denial):
    if outcome == "completed":
        if write:
            return "The return was confirmed by the company's system."
        return "The requested company information was retrieved."
    if outcome == "denied":
        return (_denial_reason(denial) or "The request was denied").rstrip(".") + "."
    return {
        "unresolved": "The company outcome is not yet confirmed.",
        "awaiting_approval": "The return is waiting for operator approval.",
        "needs_input": "The request needs more information.",
        "failed": "The operation failed without a confirmed successful result.",
    }[outcome]


def _policy(doc, denial):
    evaluation_denial = denial and denial.get("code") not in APPROVAL_DENIALS
    decision = "not_evaluated"
    code = None
    reason = "Business policy was not evaluated."
    if evaluation_denial:
        decision = "denied"
        code = denial.get("code")
        reason = _denial_reason(denial)
    elif doc.get("plan") or doc.get("receipt"):
        decision = "allowed"
        reason = "The request met the applied business policy."
    return {
        "policy_version": doc.get("policy_version"),
        "policy_decision": decision,
        "policy_code": code,
        "policy_reason": reason,
    }


def _authorization(doc, events, denial):
    decision = "not_evaluated"
    reason = "The request did not reach the resource authorization check."
    if any(event["type"] == "authorization.allowed" for event in events):
        decision = "allowed"
        reason = "Customer access and capability scope were authorized."
    elif denial:
        decision = "denied"
        reason = _denial_reason(denial)
    terms = None
    plan = doc.get("plan")
    if plan:
        terms = {
            "fee_cents": plan["fee_cents"],
            "currency": plan["currency"],
        }
    return {
        "grant_id": doc.get("grant_id"),
        "scope": doc["capability"],
        "decision": decision,
        "reason": reason,
        **_policy(doc, denial),
        "terms": terms,
    }


def _operator_decision(doc, events):
    approval = doc.get("approval") or {}
    decision_event = _last_event(events, {"approval.granted", "approval.denied", "approval.withdrawn"})
    operator_id = None
    at = None
    if decision_event:
        operator_id = decision_event["data"].get("operator_id")
        at = decision_event["created_at"]
    return {
        "status": approval.get("status", "not_required"),
        "operator_id": operator_id,
        "at": at,
    }


def _company_confirmation(doc, operation_state, operation):
    evidence = doc.get("receipt") or {}
    status = "not_confirmed"
    if doc["capability"] == "returns.create":
        if evidence.get("verification") == "verified":
            status = "verified"
    elif evidence:
        status = evidence.get("verification")
    state = None
    if operation_state:
        state = operation_state[0]
    return {
        "status": status,
        "provider": evidence.get("provider"),
        "return_id": (evidence.get("resource") or {}).get("return_id"),
        "verified_at": evidence.get("verified_at"),
        "as_of": evidence.get("as_of"),
        "operation_id": (operation or {}).get("id"),
        "operation_state": state,
    }


def _unresolved(doc, events, outcome, write):
    if outcome == "unresolved":
        error = doc.get("error") or {}
        mismatch = _last_event(events, {"verification.mismatch"})
        if error.get("code") == "verification_mismatch" or mismatch:
            return ["The company's evidence does not match the requested return; operator investigation is needed."]
        if write:
            return [
                "The company has not confirmed whether the return was created. "
                "Nothing will be resent until it is reconciled."
            ]
        return ["The company has not supplied confirmed read evidence."]
    if outcome == "awaiting_approval":
        return ["An operator must approve or deny the exact plan before execution."]
    if outcome == "needs_input":
        return ["Submit the missing information in a new request."]
    return []


def _timeline(events):
    timeline = []
    for event in events:
        if event["type"] == "policy.denied":
            reason = _denial_reason(event["data"]) or "The business policy denied the request"
            sentence = reason.rstrip(".") + "."
        else:
            sentence = EVENT_SENTENCES.get(event["type"], "The gateway recorded an additional audit event.")
        timeline.append({
            "at": event["created_at"],
            "sentence": sentence,
            "type": event["type"],
        })
    return timeline


def build_receipt(doc, events, operation_state, environment, *, business_name=None, operation=None):
    """Build a deterministic projection, without provider calls or ledger changes."""
    denial_event = _last_event(events, {"policy.denied"})
    denial = {}
    if denial_event:
        denial = denial_event["data"]
    confirmation = _company_confirmation(doc, operation_state, operation)
    confirmed = confirmation["status"] != "not_confirmed"
    outcome = _outcome(doc, confirmed)
    write = doc["capability"] == "returns.create"
    simulated = environment != "live"
    notice = None
    if simulated:
        notice = SIMULATED_NOTICE
    return {
        "version": "operation-receipt/v1",
        "id": "receipt_" + doc["id"],
        "intent_id": doc["id"],
        "capability": doc["capability"],
        "title": _title(doc),
        "issued_at": doc["updated_at"],
        "business": {
            "tenant_id": doc["tenant_id"],
            "display_name": business_name or doc["tenant_id"],
        },
        "environment": environment,
        "simulated": simulated,
        "simulated_notice": notice,
        "outcome": outcome,
        "headline": _headline(outcome, write, denial),
        "requested_by": {
            "principal_id": doc["principal_id"],
            "customer_id": doc["customer_id"],
            "at": doc["created_at"],
        },
        "authorization": _authorization(doc, events, denial),
        "operator_decision": _operator_decision(doc, events),
        "company_confirmation": confirmation,
        "unresolved": _unresolved(doc, events, outcome, write),
        "timeline": _timeline(events),
    }


def load_receipt(engine, actor, intent_id, profile):
    engine.get(actor, intent_id)
    with engine.store.tx() as conn:
        doc = conn.intent(actor.tenant_id, intent_id)["document"]
        state = conn.operation_state(actor.tenant_id, intent_id)
        operation = None
        if state:
            operation = conn.intent_operation(actor.tenant_id, intent_id)
        return build_receipt(
            doc,
            conn.events(actor.tenant_id, intent_id),
            state,
            profile.environment,
            business_name=profile.display_name,
            operation=operation,
        )
