"""Read-only, human-readable projections of the intent ledger."""

SIMULATED_NOTICE = "Simulated: fixture/test provider data. No real customer, order or money was involved."
POLICY_REASONS = {
    "return_window_closed": "The order is outside the business return window",
    "operator_denied": "The business operator declined this plan",
    "resource_not_accessible": "The order is unavailable to this customer",
}
EVENT_SENTENCES = {
    "intent.received": "The gateway received the request.",
    "authorization.allowed": "Customer access and capability authorization were checked.",
    "input.required": "More information is needed to continue.",
    "plan.created": "The gateway prepared the return terms.",
    "approval.required": "The plan was sent for operator approval.",
    "approval.granted": "The operator approved the exact plan.",
    "approval.denied": "The operator declined the plan.",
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


def build_receipt(doc, events, operation_state, environment, *, business_name=None, operation=None):
    """Build a deterministic projection, without provider calls or ledger changes."""
    status = doc["status"]
    evidence = doc.get("receipt") or {}
    approval = doc.get("approval") or {}
    plan = doc.get("plan")
    error = doc.get("error") or {}
    denial = next((e["data"] for e in reversed(events) if e["type"] == "policy.denied"), None)
    reason = POLICY_REASONS.get((denial or {}).get("code"), (denial or {}).get("message"))
    outcome = {"succeeded": "completed", "denied": "denied", "pending_approval": "awaiting_approval",
               "needs_input": "needs_input", "failed": "failed"}.get(status, "unresolved")
    write = doc["capability"] == "returns.create"
    confirmed = evidence.get("verification") == "verified" if write else bool(evidence)
    if outcome == "completed" and not confirmed:
        outcome = "unresolved"
    unresolved = []
    if outcome == "unresolved":
        if error.get("code") == "verification_mismatch" or any(e["type"] == "verification.mismatch" for e in events):
            unresolved.append("The company's evidence does not match the requested return; operator investigation is needed.")
        elif write:
            unresolved.append("The company has not confirmed whether the return was created. Nothing will be resent until it is reconciled.")
        else:
            unresolved.append("The company has not supplied confirmed read evidence.")
    elif outcome == "awaiting_approval":
        unresolved.append("An operator must approve or deny the exact plan before execution.")
    elif outcome == "needs_input":
        unresolved.append("Submit the missing information in a new request.")
    headlines = {"completed": "The return was confirmed by the company's system." if write else "The requested company information was retrieved.",
                 "denied": (reason or "The request was denied") + ".", "unresolved": "The company outcome is not yet confirmed.",
                 "awaiting_approval": "The return is waiting for operator approval.", "needs_input": "The request needs more information.",
                 "failed": "The operation failed without a confirmed successful result."}
    decision_event = next((e for e in reversed(events) if e["type"] in {"approval.granted", "approval.denied"}), None)
    auth_allowed = any(e["type"] == "authorization.allowed" for e in events)
    policy_decision = "denied" if denial else "allowed" if plan or evidence else "not_evaluated"
    return {
        "version": "operation-receipt/v1", "id": "receipt_" + doc["id"], "intent_id": doc["id"],
        "capability": doc["capability"],
        "title": (("Return request for order " if write else "Order tracking for ") + doc["input"].get("order_id", "not supplied"))
                 if doc["capability"] != "products.search" else "Product search",
        "issued_at": doc["updated_at"], "business": {"tenant_id": doc["tenant_id"], "display_name": business_name or doc["tenant_id"]},
        "environment": environment, "simulated": environment != "live",
        "simulated_notice": SIMULATED_NOTICE if environment != "live" else None,
        "outcome": outcome, "headline": headlines[outcome],
        "requested_by": {"principal_id": doc["principal_id"], "customer_id": doc["customer_id"], "at": doc["created_at"]},
        "authorization": {"grant_id": doc.get("grant_id"), "scope": doc["capability"],
                          "decision": "allowed" if auth_allowed else "denied" if denial else "not_evaluated",
                          "reason": "Customer access and capability scope were authorized." if auth_allowed else reason or "The request did not reach the resource authorization check.",
                          "policy_version": doc.get("policy_version"), "policy_decision": policy_decision,
                          "policy_code": (denial or {}).get("code"), "policy_reason": reason or ("The request met the applied business policy." if policy_decision == "allowed" else "Business policy was not evaluated."),
                          "terms": {"fee_cents": plan["fee_cents"], "currency": plan["currency"]} if plan else None},
        "operator_decision": {"status": approval.get("status", "not_required"),
                              "operator_id": decision_event["data"].get("operator_id") if decision_event else None,
                              "at": decision_event["created_at"] if decision_event else None},
        "company_confirmation": {"status": ("verified" if write else evidence.get("verification")) if confirmed else "not_confirmed",
                                 "provider": evidence.get("provider"), "return_id": (evidence.get("resource") or {}).get("return_id"),
                                 "verified_at": evidence.get("verified_at"), "as_of": evidence.get("as_of"),
                                 "operation_id": (operation or {}).get("id"),
                                 "operation_state": operation_state[0] if operation_state else None},
        "unresolved": unresolved,
        "timeline": [{"at": e["created_at"], "sentence": (POLICY_REASONS.get(e["data"].get("code"), e["data"].get("message", "The business policy denied the request")) + ".")
                      if e["type"] == "policy.denied" else EVENT_SENTENCES.get(e["type"], "The gateway recorded an additional audit event."), "type": e["type"]} for e in events],
    }


def load_receipt(engine, actor, intent_id, profile):
    engine.get(actor, intent_id)
    with engine.store.tx() as conn:
        doc = conn.intent(actor.tenant_id, intent_id)["document"]
        state = conn.operation_state(actor.tenant_id, intent_id)
        operation = conn.intent_operation(actor.tenant_id, intent_id) if state else None
        return build_receipt(doc, conn.events(actor.tenant_id, intent_id), state, profile.environment,
                             business_name=profile.display_name, operation=operation)
