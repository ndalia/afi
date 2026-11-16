"""Fixture ``company-agent/v1`` service for transport tests until bot 14's runtime lands (#60).

Adds ``/v1/agent/requests`` routes to a real gateway app. They follow bot 14's published shapes
(``gateway/agent/contract.py`` on #60) but contain no planner: a structured outcome becomes
exactly one engine intent, created through the gateway's own ``/v1/intents`` routes in-process
with the caller's ``Authorization``. Authentication, scopes, policy, idempotency, approval and
verification therefore stay the engine's. Natural-language outcomes are refused as
``unsupported_request``. Requests live in memory, per process. Test asset only.

    python tests/transports/agent_fixture.py --port 8040     # GATEWAY_* settings from the environment
"""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import threading
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

CONTRACT, RECEIPT = "company-agent/v1", "company-agent-receipt/v1"
PLANNER = {"id": "transport-fixture", "version": "1", "kind": "deterministic_fixture"}
KEY_PATTERN = r"^[A-Za-z0-9._:-]{1,128}$"
TERMINAL = {"completed", "denied", "failed", "partial", "cancelled"}
STEP_STATUS = {"pending_approval": "awaiting_approval", "verification_pending": "verification_pending",
               "succeeded": "succeeded", "denied": "denied", "failed": "failed"}
REQUEST_STATUS = {"pending_approval": "awaiting_approval", "verification_pending": "verification_pending",
                  "succeeded": "completed", "denied": "denied", "failed": "failed", "needs_input": "needs_input"}
VERIFIERS = {"returns.create": "provider_readback_by_operation_key"}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class AgentConstraints(_Strict):
    max_fee_cents: int = Field(default=0, ge=0, le=100_000)
    currency: Literal["USD"] = "USD"
    max_steps: int = Field(default=4, ge=1, le=8)
    max_provider_calls: int = Field(default=8, ge=1, le=16)
    max_elapsed_seconds: int = Field(default=3_600, ge=1, le=86_400)


class StructuredOutcome(_Strict):
    kind: Literal["structured"]
    capability: Literal["products.search", "orders.track", "returns.create"]
    input: dict[str, Any] = Field(default_factory=dict)


class NaturalLanguageOutcome(_Strict):
    kind: Literal["natural_language"]
    text: str = Field(min_length=1, max_length=1_000)


class AgentRequest(_Strict):
    outcome: Annotated[StructuredOutcome | NaturalLanguageOutcome, Field(discriminator="kind")]
    constraints: AgentConstraints = Field(default_factory=AgentConstraints)
    note: str | None = Field(default=None, max_length=500)


class AgentContinuation(_Strict):
    revision: int = Field(ge=1)
    answers: dict[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")], Any] = Field(default_factory=dict,
                                                                                         max_length=16)
    constraints: AgentConstraints | None = None


class CancelRequest(_Strict):
    revision: int = Field(ge=1)


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def error(status, code, message, **extra):
    return JSONResponse({"detail": {"code": code, "message": message, **extra}}, status_code=status)


class FixtureAgent:
    def __init__(self, app):
        self.app, self.lock = app, threading.Lock()
        self.requests: dict[str, dict] = {}
        self.keys: dict[tuple[str, str], tuple[str, str]] = {}

    async def engine(self, method, path, authorization, body=None, key=None):
        headers = {"Authorization": authorization}
        if key:
            headers["Idempotency-Key"] = key
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://afi.internal",
                                     follow_redirects=False) as client:
            return await client.request(method, path, headers=headers, json=body)

    @staticmethod
    def owner(request: Request):
        return hashlib.sha256(request.headers.get("authorization", "").encode()).hexdigest()

    async def parse(self, request, model):
        try:
            return model.model_validate(json.loads(await request.body() or b"null")), None
        except ValueError as exc:
            errors = [{"loc": list(e.get("loc", ())), "type": e.get("type"), "msg": e.get("msg")}
                      for e in exc.errors()] if isinstance(exc, ValidationError) else []
            return None, error(422, "invalid_request", "Request does not match company-agent/v1", errors=errors)

    async def dispatch(self, record, authorization):
        """One engine intent per revision. Engine refusals that create nothing propagate unchanged."""
        outcome = record["normalized"]
        body = {"capability": outcome["capability"], "input": outcome["input"],
                "constraints": {"max_fee_cents": record["constraints"]["max_fee_cents"]}}
        if record.get("note"):
            body["note"] = record["note"]
        response = await self.engine("POST", "/v1/intents", authorization, body,
                                     key=f"agent.{record['id']}.r{record['revision']}")
        if response.status_code == 200:
            record["provider_calls"] += 1
            record["intent"] = response.json()
            record["events"].append({"type": "step.dispatched", "at": now(), "revision": record["revision"],
                                     "data": {"intent_id": record["intent"]["id"]}})
            return None
        detail = response.json().get("detail") if response.headers.get("content-type", "").startswith(
            "application/json") else None
        code = detail.get("code") if isinstance(detail, dict) else None
        if response.status_code == 403 and code in {"scope_required", "capability_not_enabled"}:
            record["terminal"] = ("denied", {"code": "capability_not_permitted", "message": detail["message"],
                                             "step_id": None, "cause": code})
            return None
        if response.status_code == 422 and code == "invalid_input":
            record["terminal"] = ("failed", {"code": "step_failed", "message": detail["message"],
                                             "step_id": self.step_id(record), "cause": code})
            return None
        headers = {k: v for k, v in response.headers.items() if k.lower() == "retry-after"}
        return JSONResponse(response.json() if code else {"detail": {"code": "engine_error",
                                                                      "message": "Engine refused"}},
                            status_code=response.status_code, headers=headers)

    @staticmethod
    def step_id(record):
        return "s1_" + record["normalized"]["capability"].replace(".", "_")

    def view(self, record):
        intent, revision = record.get("intent"), record["revision"]
        status, err, plan, clarification, effects, receipt, result = None, None, None, None, [], None, None
        rid, path = record["id"], f"/v1/agent/requests/{record['id']}"
        if record.get("terminal"):
            status, err = record["terminal"]
        elif intent:
            status = REQUEST_STATUS[intent["status"]]
        if record.get("cancelled"):
            status = "cancelled"
        capability = (record["normalized"] or {}).get("capability")
        if intent and intent["status"] == "needs_input" and not record.get("cancelled"):
            missing = (intent.get("result") or {}).get("missing_fields") or []
            clarification = {"revision": revision, "conflicts": [],
                             "message": "Specific details are needed before this can be planned",
                             "missing_fields": [{"field": f, "prompt": f"Provide {f} for {capability}",
                                                 "capability": capability} for f in missing]}
        elif intent and intent["status"] != "needs_input":
            step = {"id": self.step_id(record), "kind": "read" if capability != "returns.create" else "write",
                    "capability": capability, "capability_version": "1", "evaluator": None, "binding": None,
                    "input": intent["input"], "depends_on": [], "preconditions": [],
                    "verifier": {"kind": VERIFIERS.get(capability, "authoritative_read"),
                                 "description": "Engine verifier for the step's intent"},
                    "requires_approval": bool(intent.get("approval")),
                    "status": STEP_STATUS[intent["status"]], "intent_id": intent["id"],
                    "error": intent.get("error")}
            pinned = {"steps": [{k: v for k, v in step.items() if k != "status"}], "constraints": record["constraints"],
                      "policy": intent["policy_version"]}
            expires = (intent.get("approval") or {}).get("expires_at") or (
                datetime.fromisoformat(record["created_at"]) + timedelta(
                    seconds=record["constraints"]["max_elapsed_seconds"])).isoformat()
            plan = {"id": f"plan_{rid}_r{revision}", "revision": revision, "planner": PLANNER, "steps": [step],
                    "constraints": record["constraints"], "policy_version": intent["policy_version"],
                    "knowledge_revisions": [], "digest": digest(pinned), "created_at": intent["created_at"],
                    "expires_at": expires}
            engine_receipt = intent.get("receipt") or {}
            if capability == "returns.create" and intent["status"] in {"succeeded", "verification_pending"}:
                verified = intent["status"] == "succeeded"
                effects = [{"step_id": step["id"], "kind": "return_created",
                            "state": "verified" if verified else "unknown", "intent_id": intent["id"],
                            "operation_id": engine_receipt.get("operation_id"),
                            "resource": engine_receipt.get("resource") if verified else None}]
            if intent["status"] == "verification_pending" and not err:
                err = {"code": "outcome_unknown", "message": "The write's outcome is not yet verified",
                       "step_id": step["id"], "cause": (intent.get("error") or {}).get("code")}
            if intent["status"] in {"denied", "failed"} and not err:
                err = {"code": "step_denied" if intent["status"] == "denied" else "step_failed",
                       "message": (intent.get("error") or {}).get("message", intent["status"]),
                       "step_id": step["id"], "cause": (intent.get("error") or {}).get("code")}
            if intent["status"] == "succeeded" and status == "completed":
                result = intent.get("result")
                receipt = {"id": f"agrc_{rid}_r{revision}", "version": RECEIPT, "request_id": rid,
                           "revision": revision, "plan_id": plan["id"], "plan_digest": plan["digest"],
                           "status": "completed", "planner": PLANNER, "policy_version": intent["policy_version"],
                           "knowledge_revisions": [],
                           "steps": [{"step_id": step["id"], "capability": capability, "capability_version": "1",
                                      "intent_id": intent["id"], "engine_receipt_id": engine_receipt["id"],
                                      "operation_id": engine_receipt.get("operation_id"),
                                      "verification": engine_receipt["verification"],
                                      "verified_at": engine_receipt["verified_at"],
                                      "provider": engine_receipt["provider"]}],
                           "effects": effects, "issued_at": now(),
                           "statement": ("A return record was verified in the business's system. It is not a "
                                         "refund, shipment or settlement." if capability == "returns.create"
                                         else "The result was read from the business's system.")}
        next_actions = {
            "needs_input": [{"kind": "provide_input", "message": "Answer the missing fields with a continuation",
                             "after_seconds": None, "fields": [m["field"] for m in
                                                               (clarification or {}).get("missing_fields", [])],
                             "method": "POST", "path": path + "/continuations"}],
            "awaiting_approval": [{"kind": "wait_for_approval", "message": "A business operator decides this plan",
                                   "after_seconds": 2, "fields": [], "method": "GET", "path": path}],
            "verification_pending": [{"kind": "poll", "message": "The outcome is unknown; poll, never resubmit",
                                      "after_seconds": 2, "fields": [], "method": "GET", "path": path}],
            "denied": [{"kind": "submit_new_request", "message": "Changed meaning needs a new request key",
                        "after_seconds": None, "fields": [], "method": None, "path": None}],
            "failed": [{"kind": "contact_business", "message": "The business must resolve this",
                        "after_seconds": None, "fields": [], "method": None, "path": None}],
        }.get(status, [{"kind": "none", "message": "Nothing to do", "after_seconds": None, "fields": [],
                        "method": None, "path": None}])
        plan_fee = ((intent or {}).get("plan") or {}).get("fee_cents")
        return {"id": rid, "contract": CONTRACT, "revision": revision, "status": status,
                "outcome": record["outcome"], "normalized": record["normalized"], "constraints": record["constraints"],
                "plan": plan, "clarification": clarification, "next_actions": next_actions, "citations": [],
                "result": result, "effects": effects, "receipt": receipt, "error": err,
                "budget": {"steps": 1 if intent else 0, "planner_calls": 0, "provider_calls": record["provider_calls"],
                           "elapsed_seconds": int((datetime.now(timezone.utc) -
                                                   datetime.fromisoformat(record["created_at"])).total_seconds()),
                           "authorized_fee_cents": record["constraints"]["max_fee_cents"],
                           "planned_fee_cents": plan_fee},
                "events": record["events"], "created_at": record["created_at"], "updated_at": now()}

    async def refresh(self, record, authorization):
        intent = record.get("intent")
        if intent and not record.get("cancelled") and intent["status"] in {"pending_approval", "verification_pending"}:
            response = await self.engine("GET", f"/v1/intents/{intent['id']}", authorization)
            if response.status_code != 200:
                return JSONResponse(response.json(), status_code=response.status_code)
            record["intent"] = response.json()
        return None

    def owned(self, request, request_id):
        record = self.requests.get(request_id)
        if record is None or record["owner"] != self.owner(request):
            return None
        return record

    def router(self):
        router = APIRouter(prefix="/v1/agent", tags=["company agent (fixture)"])

        @router.post("/requests")
        async def create(request: Request):
            key = request.headers.get("idempotency-key", "")
            if not re.fullmatch(KEY_PATTERN, key):
                return error(422, "invalid_idempotency_key", "Idempotency-Key is required")
            body, failure = await self.parse(request, AgentRequest)
            if failure:
                return failure
            owner, auth = self.owner(request), request.headers.get("authorization", "")
            fingerprint = digest(body.model_dump(mode="json"))
            seen = self.keys.get((owner, key))
            if seen:
                if seen[0] != fingerprint:
                    return error(409, "request_key_conflict", "This request key was used for a different request")
                record = self.requests[seen[1]]
                failure = await self.refresh(record, auth)
                return failure or self.view(record)
            # The engine authenticates the caller on the first call below; nothing is stored before that.
            created = now()
            record = {"id": "agr_" + uuid4().hex[:16], "owner": owner, "revision": 1, "created_at": created,
                      "outcome": body.outcome.model_dump(mode="json"), "note": body.note,
                      "constraints": body.constraints.model_dump(mode="json"), "provider_calls": 0,
                      "events": [{"type": "request.received", "at": created, "revision": 1, "data": {}}]}
            if body.outcome.kind == "natural_language":
                check = await self.engine("GET", "/v1/capabilities", auth)
                if check.status_code != 200:
                    return JSONResponse(check.json(), status_code=check.status_code)
                record["normalized"] = None
                record["terminal"] = ("denied", {"code": "unsupported_request", "step_id": None, "cause": None,
                                                 "message": "This fixture plans structured outcomes only"})
            else:
                record["normalized"] = record["outcome"]
                failure = await self.dispatch(record, auth)
                if failure:
                    return failure
            with self.lock:
                self.requests[record["id"]] = record
                self.keys[(owner, key)] = (fingerprint, record["id"])
            return self.view(record)

        @router.get("/requests/{request_id}")
        async def read(request_id: str, request: Request):
            record = self.owned(request, request_id)
            if record is None:
                return error(404, "not_found", "Request not found")
            failure = await self.refresh(record, request.headers.get("authorization", ""))
            return failure or self.view(record)

        @router.post("/requests/{request_id}/continuations")
        async def continuation(request_id: str, request: Request):
            record = self.owned(request, request_id)
            if record is None:
                return error(404, "not_found", "Request not found")
            key = request.headers.get("idempotency-key", "")
            if not re.fullmatch(KEY_PATTERN, key):
                return error(422, "invalid_idempotency_key", "Idempotency-Key is required")
            body, failure = await self.parse(request, AgentContinuation)
            if failure:
                return failure
            fingerprint = digest({"request": request_id, **body.model_dump(mode="json")})
            seen = self.keys.get((record["owner"], key))
            if seen:
                if seen != (fingerprint, request_id):
                    return error(409, "request_key_conflict", "This request key was used for a different request")
                return self.view(record)
            current = self.view(record)
            if current["status"] != "needs_input":
                return error(409, "revision_not_allowed", "Continuations are accepted only in needs_input")
            if body.revision != record["revision"]:
                return error(409, "revision_conflict", f"The current revision is {record['revision']}")
            auth = request.headers.get("authorization", "")
            previous = dict(record)
            normalized = dict(record["normalized"])
            normalized["input"] = {**normalized["input"], **body.answers}
            record.update(revision=record["revision"] + 1, normalized=normalized)
            if body.constraints is not None:
                record["constraints"] = body.constraints.model_dump(mode="json")
            record["events"].append({"type": "request.continued", "at": now(), "revision": record["revision"],
                                     "data": {"fields": sorted(body.answers)}})
            failure = await self.dispatch(record, auth)
            if failure:
                record.clear()
                record.update(previous)
                return failure
            with self.lock:
                self.keys[(record["owner"], key)] = (fingerprint, request_id)
            return self.view(record)

        @router.post("/requests/{request_id}/cancel")
        async def cancel(request_id: str, request: Request):
            record = self.owned(request, request_id)
            if record is None:
                return error(404, "not_found", "Request not found")
            body, failure = await self.parse(request, CancelRequest)
            if failure:
                return failure
            failure = await self.refresh(record, request.headers.get("authorization", ""))
            if failure:
                return failure
            status = self.view(record)["status"]
            if status == "cancelled" and body.revision == record["revision"]:
                return self.view(record)
            if status in TERMINAL:
                return error(409, "not_cancellable", "The request is already finished")
            if body.revision != record["revision"]:
                return error(409, "revision_conflict", f"The current revision is {record['revision']}")
            if status in {"awaiting_approval", "verification_pending"}:  # As bot 14's runtime: in-flight steps.
                return error(409, "not_cancellable", "A step is already with the business; ask the business "
                             "operator to decline it, or wait for its outcome")
            record["cancelled"] = True
            record["events"].append({"type": "request.cancelled", "at": now(), "revision": record["revision"],
                                     "data": {}})
            return self.view(record)

        return router


def install(app):
    """Add the fixture routes unless the gateway already serves bot 14's real ``/v1/agent`` runtime."""
    if any(path.startswith("/v1/agent/") for path in app.openapi().get("paths", {})):
        return app
    app.include_router(FixtureAgent(app).router())
    return app


def main(argv=None):
    import uvicorn
    from gateway.app import create_app
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args(argv)
    uvicorn.run(install(create_app()), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
