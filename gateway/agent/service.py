"""The company-agent application service (``company-agent/v1``).

It sequences a validated plan whose every executable step is one ordinary engine intent
(``Engine.create`` / ``Engine.get``) under a deterministic idempotency key, so a retry or a
crash replays the same intent instead of dispatching again. Authorization, approval binding,
durable operations, reconciliation and verification stay in the engine: this is not a second
orchestrator. HTTP and protocol adapters call this service and nothing else.
"""
from contextlib import contextmanager
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
import threading
from typing import Callable
from uuid import uuid4

from fastapi import HTTPException
from pydantic import TypeAdapter, ValidationError

from gateway.agent.contract import (CONTRACT_VERSION, MAX_PLANNER_CALLS, RECEIPT_VERSION, TERMINAL_STATUSES,
                                    AgentContinuation, AgentRequest, AgentRequestView, CancelRequest, Citation,
                                    KnowledgeContext, KnowledgeProvider, NeedsInputProposal, Planner,
                                    PlannerCapability, PlannerInput, PlannerProposal, PlannerUnavailable,
                                    RetrievalRequest,
                                    UnsupportedProposal)
from gateway.agent.knowledge import FixtureKnowledge, as_context
from gateway.agent.planner import FixturePlanner
from gateway.agent.store import AgentStore
from gateway.agent.validation import InvalidPlan, validate
from gateway.models import INPUT_MODELS, Constraints, IntentRequest

MAX_EVENTS = 100
IN_FLIGHT = ("running", "awaiting_approval", "verification_pending")
PROPOSAL = TypeAdapter(PlannerProposal)
VERIFIERS = {
    "read": ("authoritative_read", "Read through the company's bound connector; ownership checked by the engine"),
    "evaluate": ("evaluation", "Advisory check on the authoritative read; the engine still decides eligibility"),
    "write": ("provider_readback_by_operation_key", "The engine reads the provider record back by its operation key"),
}
PRECONDITIONS = {
    "read": ["caller owns the order (engine)", "capability permitted and enabled"],
    "evaluate": [],
    "write": ["connector binding unchanged since planning", "plan not expired", "within budget",
              "operator approval of the exact engine plan (engine)"],
}
RETRYABLE_WITH_NEW_REQUEST = {"plan_expired", "plan_stale", "budget_exceeded", "fee_constraint_exceeded",
                              "approval_expired", "plan_changed"}


def _error(status, code, message):
    return HTTPException(status, detail={"code": code, "message": message})


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class CompanyAgent:
    def __init__(self, store: AgentStore, engine, enabled_capabilities: Callable[[str], frozenset[str]],
                 bindings: Callable[[str, str, str], tuple[str, str] | None], *,
                 planner: Planner | None = None, knowledge: KnowledgeProvider | None = None,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.store, self.engine, self.enabled, self.bindings = store, engine, enabled_capabilities, bindings
        self.planner = planner or FixturePlanner()
        self.knowledge = knowledge or FixtureKnowledge(policy_version=lambda actor: engine.policy(actor)["version"])
        self.clock = clock
        self._locks, self._guard = defaultdict(threading.Lock), threading.Lock()

    # ---- public operations -------------------------------------------------------------

    def submit(self, actor, req: AgentRequest, key: str) -> AgentRequestView:
        if req.outcome.kind == "structured":
            try:  # missing fields are clarified later; unknown or malformed fields fail now
                INPUT_MODELS[req.outcome.capability].model_validate(req.outcome.input)
            except ValidationError:
                raise _error(422, "invalid_request", "The outcome input does not match the capability") from None
        body_hash = _digest(req.model_dump(mode="json"))
        now = self._now()
        doc = {"id": "agr_" + uuid4().hex, "contract": CONTRACT_VERSION, "revision": 1, "status": "planning",
               "outcome": req.outcome.model_dump(mode="json"), "normalized": None,
               "constraints": req.constraints.model_dump(mode="json"), "plan": None, "clarification": None,
               "next_actions": [], "citations": [], "result": None, "effects": [], "receipt": None, "error": None,
               "budget": {"steps": 0, "planner_calls": 0, "provider_calls": 0, "elapsed_seconds": 0,
                          "authorized_fee_cents": req.constraints.max_fee_cents, "planned_fee_cents": None},
               "events": [], "created_at": now, "updated_at": now,
               "_revision_started_at": now, "_answers": {}, "_step_results": {}, "_step_receipts": {}}
        self._event(doc, "request.received", {"outcome_kind": req.outcome.kind})
        existing = self.store.insert(actor, key, body_hash, doc)
        if existing is not None:
            stored, stored_hash = existing
            if stored_hash != body_hash:
                raise _error(409, "request_key_conflict", "This request key was used for a different request")
            doc = stored
        return self._run(actor, doc["id"])

    def get(self, actor, request_id: str) -> AgentRequestView:
        return self._run(actor, request_id)

    def continue_(self, actor, request_id: str, body: AgentContinuation, key: str) -> AgentRequestView:
        body_hash = _digest(body.model_dump(mode="json"))
        with self._lock(actor, request_id):
            doc = self._load(actor, request_id)
            prior = self.store.continuation(actor, request_id, key)
            if prior is not None:
                if prior[0] != body_hash:
                    raise _error(409, "request_key_conflict", "This continuation key was used for a different body")
                return self._advance_and_save(actor, doc)
            if doc["status"] != "needs_input":
                raise _error(409, "revision_not_allowed", "Continuations are accepted only in needs_input")
            if body.revision != doc["revision"]:
                raise _error(409, "revision_conflict", f"The current revision is {doc['revision']}")
            answers = {**doc["_answers"], **body.answers}
            capability = (doc["normalized"] or {}).get("capability")
            model = INPUT_MODELS.get(capability)
            known = set(model.model_fields) if model else {f for m in INPUT_MODELS.values() for f in m.model_fields}
            if unknown := sorted(set(body.answers) - known):
                raise _error(422, "invalid_answer", f"{unknown[0]} is not an input of this outcome")
            if model is not None:
                try:
                    model.model_validate({**doc["normalized"]["input"], **answers})
                except ValidationError:
                    raise _error(422, "invalid_answer", "An answer does not match the capability's input") from None
            now = self._now()
            doc.update(revision=doc["revision"] + 1, status="planning", plan=None, clarification=None, error=None,
                       next_actions=[], _answers=answers, _revision_started_at=now, _step_results={},
                       _step_receipts={})
            if body.constraints is not None:
                doc["constraints"] = body.constraints.model_dump(mode="json")
                doc["budget"]["authorized_fee_cents"] = body.constraints.max_fee_cents
            self._event(doc, "revision.created", {"answered": sorted(body.answers),
                                                  "constraints_changed": body.constraints is not None})
            doc["updated_at"] = now
            self.store.apply_continuation(actor, doc, key, body_hash, now)
            return self._advance_and_save(actor, doc)

    def cancel(self, actor, request_id: str, body: CancelRequest) -> AgentRequestView:
        with self._lock(actor, request_id):
            doc = self._load(actor, request_id)
            if doc["status"] == "cancelled" and body.revision == doc["revision"]:
                return self._view(doc)
            if doc["status"] in TERMINAL_STATUSES:
                raise _error(409, "not_cancellable", "The request already finished")
            if body.revision != doc["revision"]:
                raise _error(409, "revision_conflict", f"The current revision is {doc['revision']}")
            steps = (doc["plan"] or {}).get("steps", [])
            if any(s["status"] in IN_FLIGHT and s["status"] != "awaiting_approval" for s in steps):
                raise _error(409, "not_cancellable", "A step is already with the business; wait for its outcome")
            for step in steps:
                if step["status"] == "awaiting_approval":
                    self._withdraw(actor, doc, step)
            for step in steps:
                if step["status"] == "pending":
                    step["status"] = "cancelled"
            doc["status"] = "cancelled"
            self._event(doc, "request.cancelled", {})
            self._finish(doc)
            self._save(actor, doc)
            return self._view(doc)

    def _withdraw(self, actor, doc, step):
        """Withdraw the engine plan awaiting approval; if the operator decided first, report that instead."""
        try:
            out = self.engine.withdraw(actor, step["intent_id"])
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            # Advance as a poll would, so the request reflects the operator's decision (e.g. denied).
            self._advance_and_save(actor, doc)
            raise _error(409, "not_cancellable", "The business already decided this step; see its outcome") from None
        step["intent_id"], step["status"] = out["id"], "cancelled"
        step["error"] = out.get("error")

    # ---- sequencing --------------------------------------------------------------------

    def _run(self, actor, request_id):
        with self._lock(actor, request_id):
            return self._advance_and_save(actor, self._load(actor, request_id))

    def _advance_and_save(self, actor, doc):
        self._advance(actor, doc)
        self._recheck_access(actor, doc)
        self._finish(doc)
        self._save(actor, doc)
        return self._view(doc)

    def _recheck_access(self, actor, doc):
        """Stored results are shown only while the engine still grants access (scopes, order ownership)."""
        refreshed = set(doc.pop("_refreshed", []))
        for step in (doc["plan"] or {}).get("steps", []):
            if step["intent_id"] and step["intent_id"] not in refreshed:
                try:
                    self.engine.get(actor, step["intent_id"])
                except HTTPException as exc:
                    if exc.status_code == 404:
                        raise _error(404, "not_found", "Request not found") from None
                    raise

    def _advance(self, actor, doc):
        if doc["status"] in TERMINAL_STATUSES or doc["status"] == "needs_input":
            return
        if doc["status"] == "planning":
            self._plan(actor, doc)
            if doc["status"] != "running":
                return
            self._save(actor, doc)
        while True:
            step = self._next_step(doc)
            if step is None:
                return self._complete(doc)
            if step["status"] == "pending":
                stop = self._dispatch_guard(actor, doc, step)
                if stop:
                    return self._stop(doc, step, *stop, step_status="skipped")
                step["status"] = "running"
                doc["status"] = "running"
                if step["kind"] != "evaluate":
                    doc["budget"]["provider_calls"] += 1
                self._event(doc, "step.started", {"step_id": step["id"]})
                self._save(actor, doc)  # the intent is keyed before dispatch; a retry replays it
            self._execute(actor, doc, step)
            if step["status"] == "awaiting_approval" and self._expired(doc):
                return self._stop(doc, step, "plan_expired", "The plan expired before it was approved",
                                  step_status="failed")
            if step["status"] == "succeeded":
                self._event(doc, "step.succeeded", {"step_id": step["id"]})
                continue
            if step["status"] == "awaiting_approval":
                doc["status"] = "awaiting_approval"
                return
            if step["status"] == "verification_pending":
                doc["status"] = "verification_pending"
                return
            code = "step_denied" if step["status"] == "denied" else "step_failed"
            return self._stop(doc, step, code, step["error"]["message"], cause=step["error"]["code"])

    def _next_step(self, doc):
        steps = doc["plan"]["steps"]
        for step in steps:
            if step["status"] in IN_FLIGHT:
                return step
        done = {s["id"] for s in steps if s["status"] == "succeeded"}
        for step in steps:
            if step["status"] == "pending" and all(d in done for d in step["depends_on"]):
                return step
        return None

    def _dispatch_guard(self, actor, doc, step):
        if self._expired(doc):
            return "plan_expired", "The plan expired before this step could run"
        if self._deadline_passed(doc):
            return "budget_exceeded", "The request's time budget is spent"
        if self.engine.policy(actor)["version"] != doc["plan"]["policy_version"]:
            return "plan_stale", "The business policy changed since planning; submit a new request"
        if step["kind"] != "evaluate":
            if doc["budget"]["provider_calls"] >= doc["constraints"]["max_provider_calls"]:
                return "budget_exceeded", "The request's provider-call budget is spent"
            if step["capability"] not in self._permitted(actor):
                return "capability_not_permitted", f"{step['capability']} is no longer available to this caller"
            pin = step["binding"]
            if self.bindings(actor.tenant_id, step["capability"], pin["role"]) != (
                    pin["connector_id"], pin["connector_fingerprint"]):
                return "plan_stale", "The company's connector changed since planning; submit a new request"
        return None

    def _execute(self, actor, doc, step):
        if step["kind"] == "evaluate":
            return self._evaluate(actor, doc, step)
        if step["intent_id"]:
            # A refresh failure (outage, lost access) says nothing about the step: surface it, keep the state.
            out = self.engine.get(actor, step["intent_id"])
            doc.setdefault("_refreshed", []).append(out["id"])
            return self._apply(doc, step, out)
        try:
            req = IntentRequest(capability=step["capability"], input=step["input"],
                                constraints=Constraints(max_fee_cents=doc["constraints"]["max_fee_cents"]))
            out = self.engine.create(actor, req, step["idempotency_key"], self.enabled(actor.tenant_id))
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {}
            step["status"] = "denied" if exc.status_code in (401, 403, 404) else "failed"
            step["error"] = {"code": detail.get("code", "engine_error"),
                             "message": detail.get("message", "The gateway refused this step")}
            return
        doc.setdefault("_refreshed", []).append(out["id"])
        self._apply(doc, step, out)

    def _apply(self, doc, step, out):
        step["intent_id"] = out["id"]
        status = out["status"]
        if status == "succeeded":
            step["status"], step["error"] = "succeeded", None
            doc["_step_results"][step["id"]] = out["result"]
            doc["_step_receipts"][step["id"]] = {"receipt": out["receipt"], "capability_version": "1"}
        elif status == "pending_approval":
            step["status"] = "awaiting_approval"
            step["engine_plan_hash"] = (out.get("approval") or {}).get("plan_hash")
            doc["budget"]["planned_fee_cents"] = (out.get("plan") or {}).get("fee_cents")
            expires = (out.get("approval") or {}).get("expires_at")
            if expires and datetime.fromisoformat(expires) <= self.clock():
                step["status"] = "failed"
                step["error"] = {"code": "approval_expired", "message": "The approval window closed"}
        elif status == "verification_pending":
            step["status"] = "verification_pending"
            step["error"] = out.get("error")
        elif status in ("denied", "failed"):
            step["status"] = status
            step["error"] = out.get("error") or {"code": status, "message": f"The step was {status}"}
        else:  # needs_input cannot happen for a validated step; never treat it as success
            step["status"] = "failed"
            step["error"] = {"code": "input_incomplete", "message": "The engine asked for more input"}
        if step["kind"] == "write":
            self._record_effect(doc, step, out)

    def _evaluate(self, actor, doc, step):
        order = (doc["_step_results"].get("s1_read_order") or {}).get("order") or {}
        policy = self.engine.policy(actor)
        verdict = None
        try:
            delivered = datetime.fromisoformat(order.get("delivered_at") or "")
        except ValueError:
            delivered = None
        if order.get("status") != "delivered" or delivered is None or delivered.tzinfo is None:
            verdict = ("order_not_delivered", "Only delivered orders can be returned")
        elif self.clock() - delivered > timedelta(days=policy["return_window_days"]):
            verdict = ("return_window_closed", "The order is outside the business return window")
        elif policy["return_fee_cents"] > doc["constraints"]["max_fee_cents"]:
            verdict = ("fee_constraint_exceeded", "The return fee exceeds the customer's authorized maximum")
        if verdict:
            step["status"], step["error"] = "denied", {"code": verdict[0], "message": verdict[1]}
            return
        step["status"], step["error"] = "succeeded", None
        doc["budget"]["planned_fee_cents"] = policy["return_fee_cents"]
        doc["_step_results"][step["id"]] = {"eligible": True, "advisory": True,
                                            "return_window_days": policy["return_window_days"],
                                            "fee_cents": policy["return_fee_cents"],
                                            "policy_version": policy["version"]}

    def _record_effect(self, doc, step, out):
        doc["effects"] = [e for e in doc["effects"] if e["step_id"] != step["id"]]
        receipt = out.get("receipt") or {}
        if step["status"] == "succeeded":
            doc["effects"].append({"step_id": step["id"], "kind": "return_created", "state": "verified",
                                   "intent_id": out["id"], "operation_id": receipt.get("operation_id"),
                                   "resource": receipt.get("resource")})
        elif step["status"] == "verification_pending":
            operation = next((e["data"]["operation_id"] for e in reversed(out.get("events", []))
                              if isinstance(e.get("data"), dict) and e["data"].get("operation_id")), None)
            doc["effects"].append({"step_id": step["id"], "kind": "return_created", "state": "unknown",
                                   "intent_id": out["id"], "operation_id": operation, "resource": None})

    def _stop(self, doc, step, code, message, *, cause=None, step_status=None):
        if step_status:
            step["status"] = step_status
        for other in doc["plan"]["steps"]:
            if other["status"] == "pending":
                other["status"] = "skipped"
        verified = [e for e in doc["effects"] if e["state"] == "verified"]
        doc["status"] = "partial" if verified else ("denied" if step["status"] == "denied" else "failed")
        doc["error"] = {"code": code, "message": message, "step_id": step["id"], "cause": cause}
        doc["result"] = None
        if verified:
            self._issue_receipt(doc)
        self._event(doc, "request." + doc["status"], {"code": code, "step_id": step["id"], "cause": cause})

    def _complete(self, doc):
        doc["status"], doc["error"] = "completed", None
        last = [s for s in doc["plan"]["steps"] if s["kind"] != "evaluate"][-1]
        doc["result"] = doc["_step_results"].get(last["id"])
        self._issue_receipt(doc)
        self._event(doc, "request.completed", {"plan_id": doc["plan"]["id"]})

    def _issue_receipt(self, doc):
        plan = doc["plan"]
        steps = []
        for step in plan["steps"]:
            found = doc["_step_receipts"].get(step["id"])
            if not found:
                continue
            r = found["receipt"]
            steps.append({"step_id": step["id"], "capability": step["capability"],
                          "capability_version": found["capability_version"], "intent_id": step["intent_id"],
                          "engine_receipt_id": r["id"], "operation_id": r.get("operation_id"),
                          "verification": r["verification"], "verified_at": r["verified_at"],
                          "provider": r.get("provider") or "unknown"})
        effects = [e for e in doc["effects"] if e["state"] == "verified"]
        statement = ("A return record was created and read back from the provider. This is not a refund."
                     if effects else "Only reads were performed; no external record was changed.")
        doc["receipt"] = {"id": "arc_" + uuid4().hex, "version": RECEIPT_VERSION, "request_id": doc["id"],
                          "revision": doc["revision"], "plan_id": plan["id"], "plan_digest": plan["digest"],
                          "status": doc["status"], "planner": plan["planner"],
                          "policy_version": plan["policy_version"], "knowledge": plan["knowledge"],
                          "steps": steps, "effects": effects, "statement": statement, "issued_at": self._now()}

    # ---- planning ----------------------------------------------------------------------

    def _plan(self, actor, doc):
        if doc["budget"]["planner_calls"] >= MAX_PLANNER_CALLS:
            return self._refuse(doc, "failed", "budget_exceeded", "The request's planner-call budget is spent")
        capabilities = self._planner_capabilities(actor)
        outcome = doc["outcome"]
        policy = self.engine.policy(actor)  # authoritative, in-process; knowledge prose never overrides it
        query = (outcome.get("text") or " ".join([outcome["capability"], *map(str, outcome["input"].values())]))[:500]
        try:
            knowledge = as_context(self.knowledge.context(actor, RetrievalRequest(query=query)))
        except Exception:  # knowledge is informational: its absence never changes authority
            knowledge = KnowledgeContext.model_validate({
                "schema_version": "knowledge-context/v1", "audience": "customer", "query": query,
                "status": "no_evidence", "next_step": {"code": "ask_clarification", "reason": "knowledge unavailable"},
                "passages": [], "citations": [], "conflicts": [], "authoritative_lookups": [], "source_revisions": [],
                "executable_policy_version": policy["version"], "index_version": 0, "truncated": False,
                "generated_at": self._now()})
            self._event(doc, "knowledge.unavailable", {})
        self._event(doc, "knowledge.retrieved", {"status": knowledge.status, "index_version": knowledge.index_version,
                                                 "citation_ids": [c.citation_id for c in knowledge.citations]})
        deadline = (datetime.fromisoformat(doc["_revision_started_at"])
                    + timedelta(seconds=doc["constraints"]["max_elapsed_seconds"])).isoformat()
        request = PlannerInput.model_validate({
            "request_id": doc["id"], "revision": doc["revision"],
            "authority": {"tenant_id": actor.tenant_id, "principal_id": actor.principal_id,
                          "customer_id": actor.customer_id, "scopes": sorted(actor.scopes)},
            "permitted": [c.model_dump(mode="json") for c in capabilities], "outcome": outcome,
            "structured": doc["_answers"], "constraints": doc["constraints"],
            "knowledge": knowledge.model_dump(mode="json"),
            "policy": {k: policy[k] for k in ("version", "return_window_days", "return_fee_cents",
                                              "require_return_approval")},
            "budget": {"max_steps": doc["constraints"]["max_steps"],
                       "planner_calls_remaining": MAX_PLANNER_CALLS - doc["budget"]["planner_calls"] - 1,
                       "deadline": deadline}})
        doc["budget"]["planner_calls"] += 1
        try:
            raw = self.planner.plan(request)
            proposal = PROPOSAL.validate_python(raw if isinstance(raw, dict) else raw.model_dump(mode="json"))
        except PlannerUnavailable as exc:
            return self._refuse(doc, "failed", "planner_unavailable", "The planner is unavailable; nothing was run",
                                cause=exc.code)
        except (ValidationError, AttributeError, TypeError):
            return self._refuse(doc, "failed", "planner_output_invalid", "The planner's output is not a valid "
                                "proposal; nothing was run")
        except Exception:
            return self._refuse(doc, "failed", "planner_unavailable", "The planner failed; nothing was run",
                                cause="provider_unavailable")
        if proposal.notices:
            self._event(doc, "planner.notices", {"codes": [n.code for n in proposal.notices]})
        citable = {c.citation_id: c for c in knowledge.citations}
        if isinstance(proposal, UnsupportedProposal):
            doc["citations"] = []
            return self._refuse(doc, "denied", "unsupported_request", proposal.reason)
        permitted = {c.id for c in capabilities}
        if isinstance(proposal, NeedsInputProposal):
            if proposal.normalized is not None and proposal.normalized.capability not in permitted:
                return self._refuse(doc, "denied", "capability_not_permitted",
                                    f"{proposal.normalized.capability} is not available to this caller")
            doc["normalized"] = proposal.normalized.model_dump(mode="json") if proposal.normalized else None
            doc["citations"] = [self._citation(c) for c in citable.values()]
            doc["status"] = "needs_input"
            doc["clarification"] = {"revision": doc["revision"],
                                    "missing_fields": [m.model_dump(mode="json") for m in proposal.missing_fields],
                                    "conflicts": proposal.conflicts,
                                    "message": proposal.summary or "More information is needed"}
            self._event(doc, "input.required", {"missing_fields": [m.field for m in proposal.missing_fields]})
            return
        try:
            steps = validate(proposal, capabilities, doc["constraints"]["max_steps"], set(citable),
                             outcome=doc["outcome"], answers=doc["_answers"])
        except InvalidPlan as exc:
            status = "denied" if exc.code == "capability_not_permitted" else "failed"
            return self._refuse(doc, status, exc.code, exc.message)
        specs = {c.id: c for c in capabilities}
        plan_steps = []
        for step in steps:
            binding = None
            if step.kind != "evaluate":
                role = "read" if step.kind == "read" else "write"
                pin = self.bindings(actor.tenant_id, step.capability, role)
                if pin is None:
                    return self._refuse(doc, "failed", "capability_not_permitted",
                                        f"{step.capability} has no usable connector for this company")
                binding = {"role": role, "connector_id": pin[0], "connector_fingerprint": pin[1],
                           "connection_id": pin[0] if pin[0].startswith("conn_") else None}
            kind, description = VERIFIERS[step.kind]
            plan_steps.append({
                "id": step.id, "kind": step.kind, "capability": step.capability,
                "capability_version": specs[step.capability].version if step.capability else None,
                "evaluator": step.evaluator, "binding": binding, "input": step.input, "depends_on": step.depends_on,
                "preconditions": PRECONDITIONS[step.kind], "verifier": {"kind": kind, "description": description},
                "requires_approval": step.kind == "write" and specs[step.capability].requires_approval,
                "status": "pending", "error": None, "intent_id": None, "engine_plan_hash": None,
                "idempotency_key": None if step.kind == "evaluate" else
                f"agent:{doc['id']}:r{doc['revision']}:{step.id}"})
        cited = [citable[c] for c in proposal.citations]
        knowledge_pin = {"status": knowledge.status, "citation_ids": sorted(c.citation_id for c in cited),
                         "source_revisions": [r.model_dump(mode="json") for r in knowledge.source_revisions],
                         "index_version": knowledge.index_version, "executable_policy_version": policy["version"]}
        digest = _digest({"steps": [{k: v for k, v in s.items() if k not in ("status", "intent_id", "error", "engine_plan_hash")}
                                    for s in plan_steps], "constraints": doc["constraints"],
                          "policy_version": policy["version"], "knowledge": knowledge_pin})
        doc["plan"] = {"id": "apl_" + uuid4().hex, "revision": doc["revision"],
                       "planner": self.planner.ref.model_dump(mode="json"), "steps": plan_steps,
                       "constraints": doc["constraints"], "policy_version": policy["version"],
                       "knowledge": knowledge_pin, "digest": digest, "created_at": self._now(),
                       "expires_at": deadline}
        doc["normalized"] = proposal.normalized.model_dump(mode="json")
        doc["citations"] = [self._citation(c) for c in cited]
        doc["budget"]["steps"] = len(plan_steps)
        doc["status"] = "running"
        self._event(doc, "plan.validated", {"plan_id": doc["plan"]["id"], "steps": len(plan_steps),
                                            "planner": self.planner.ref.id, "summary": proposal.summary})

    def _refuse(self, doc, status, code, message, cause=None):
        doc.update(status=status, plan=None, error={"code": code, "message": message, "step_id": None, "cause": cause})
        self._event(doc, "request.refused", {"code": code})

    def _planner_capabilities(self, actor) -> list[PlannerCapability]:
        permitted = self._permitted(actor)
        return [PlannerCapability(id=c["id"], version=c["version"], read_only=c["read_only"],
                                  requires_approval=c["requires_approval"], input_schema=c["input_schema"],
                                  required_fields=list(c["input_schema"].get("required", [])))
                for c in self.engine.capabilities(actor)["capabilities"] if c["id"] in permitted]

    def _permitted(self, actor) -> frozenset[str]:
        return frozenset(actor.scopes) & self.enabled(actor.tenant_id)

    @staticmethod
    def _citation(c) -> dict:
        return c.model_dump(mode="json")

    # ---- views and bookkeeping ---------------------------------------------------------

    def _finish(self, doc):
        doc["next_actions"] = self._next_actions(doc)
        start = datetime.fromisoformat(doc["created_at"])
        doc["budget"]["elapsed_seconds"] = max(0, int((self.clock() - start).total_seconds()))

    def _next_actions(self, doc) -> list[dict]:
        path = f"/v1/agent/requests/{doc['id']}"

        def act(kind, message, *, after=None, fields=(), method=None, at=None):
            return {"kind": kind, "message": message, "after_seconds": after, "fields": list(fields),
                    "method": method, "path": at}
        status, error = doc["status"], doc["error"] or {}
        if status == "needs_input":
            fields = [m["field"] for m in doc["clarification"]["missing_fields"]]
            return [act("provide_input", "Answer the missing fields with a continuation", fields=fields,
                        method="POST", at=path + "/continuations")]
        if status == "awaiting_approval":
            return [act("wait_for_approval", "A business operator must approve the exact plan", after=5,
                        method="GET", at=path)]
        if status == "verification_pending":
            return [act("poll", "The outcome is not yet verified; poll this request and never resubmit the write",
                        after=10, method="GET", at=path),
                    act("contact_business", "If it stays unresolved, the business reconciles it with the provider")]
        if status in ("planning", "queued", "running"):
            return [act("poll", "Work is in progress", after=2, method="GET", at=path)]
        if status in ("failed", "denied") and (error.get("code") in RETRYABLE_WITH_NEW_REQUEST
                                               or error.get("cause") in RETRYABLE_WITH_NEW_REQUEST):
            return [act("submit_new_request", f"{error['message']}. Change the request and use a new request key")]
        if status in ("failed", "partial"):
            return [act("contact_business", error.get("message") or "The business must resolve this request")]
        messages = {"completed": "Done; see the receipt", "cancelled": "Cancelled; no further steps will run"}
        return [act("none", messages.get(status, error.get("message") or "Nothing further to do"))]

    def _view(self, doc) -> AgentRequestView:
        return AgentRequestView.model_validate({k: v for k, v in doc.items() if not k.startswith("_")})

    def _event(self, doc, kind, data):
        doc["events"] = (doc["events"] + [{"type": kind, "at": self._now(), "revision": doc["revision"],
                                           "data": data}])[-MAX_EVENTS:]

    def _expired(self, doc) -> bool:
        plan = doc["plan"]
        return plan is not None and self.clock() >= datetime.fromisoformat(plan["expires_at"])

    def _deadline_passed(self, doc) -> bool:
        started = datetime.fromisoformat(doc["_revision_started_at"])
        return self.clock() >= started + timedelta(seconds=doc["constraints"]["max_elapsed_seconds"])

    def _load(self, actor, request_id):
        doc = self.store.load(actor, request_id)
        if doc is None:
            raise _error(404, "not_found", "Request not found")
        return doc

    def _save(self, actor, doc):
        doc.pop("_refreshed", None)
        doc["updated_at"] = self._now()
        self.store.save(actor, doc)

    @contextmanager
    def _lock(self, actor, request_id):
        with self._guard:
            local = self._locks[request_id]
        with local, self.store.request_lock(actor, request_id):
            yield

    def _now(self) -> str:
        return self.clock().isoformat()
