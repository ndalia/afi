"""Lab runs: inspect, read, preview and execute-and-verify.

There is no lab execution path. Read and preview submit an intent through
``Engine.create`` as the connection's fixture customer; execute approves that exact
plan through ``Engine.approve`` and reads the result back through ``Engine.get``, so
policy, approvals, the operation ledger, pinned connectors and reconciliation are
the gateway's own. The lab only refuses earlier (capability not enabled on this
connection, stale revision, wrong plan) and records what happened.
"""
from datetime import datetime, timezone
import hashlib
import json
import time
from typing import Callable, Mapping
from uuid import uuid4

from fastapi import HTTPException

from ..identity import OperatorPermission
from ..identity.http import permission_error
from ..models import ApprovalRequest, IntentRequest
from ..connections.adapters import implemented
from ..connections.schemas import LabRunCreate
from ..connections.service import ConnectionService, error
from .report import connection_report, run_report

MODE_PERMISSIONS = {"inspect": (OperatorPermission.LAB_READER,), "read": (OperatorPermission.LAB_READER,),
                    "preview": (OperatorPermission.LAB_PREVIEWER,),
                    "execute": (OperatorPermission.LAB_EXECUTOR, OperatorPermission.REVIEWER)}


def presets(resources: dict) -> dict[str, tuple[str, dict]]:
    return {"product_search": ("products.search", {"query": ""}),
            "own_order": ("orders.track", {"order_id": resources["order_id"]}),
            "eligible_return": ("returns.create", {"order_id": resources["order_id"], "reason": "lab preview"}),
            "missing_input": ("returns.create", {"order_id": resources["order_id"]})}


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class LabService:
    def __init__(self, connections: ConnectionService, engine, registry, principals: Mapping[str, object],
                 enabled: Callable[[str], frozenset[str]]):
        self.connections, self.engine, self.registry = connections, engine, registry
        self.principals = list(principals.values())
        self.enabled = enabled
        self.db = connections.db

    def _agent(self, tenant_id: str, customer_id: str):
        return next((p for p in self.principals if p.role == "agent" and p.tenant_id == tenant_id
                     and p.customer_id == customer_id), None)

    def get(self, actor, run_id: str) -> dict:
        with self.connections._lock:
            run = self.db.lab_run(self.db._store.conn, actor.tenant_id, run_id)
        if run is None:
            raise error(404, "lab_run_not_found", "Lab run not found")
        return run

    def report(self, actor, run_id: str) -> dict:
        run = self.get(actor, run_id)
        with self.connections._lock:
            conn = self.db._store.conn
            doc = self.connections._load(conn, actor, run["connection_id"])
            view = self.connections.view(conn, doc)
            check = self.db.check_run(conn, actor.tenant_id, doc["id"], run["check_run_id"]) if run.get("check_run_id") else None
        return run_report(run, view, check, self.connections.secrets.values())

    def connection_report(self, actor, connection_id: str) -> dict:
        with self.connections._lock:
            conn = self.db._store.conn
            doc = self.connections._load(conn, actor, connection_id)
            view = self.connections.view(conn, doc)
            check = self.connections.latest_check(conn, doc)
            runs = self.db.lab_runs(conn, actor.tenant_id, connection_id)
            events = self.db.events(conn, actor.tenant_id, connection_id)
        return connection_report(view, check, runs, events, self.connections.secrets.values())

    def run(self, actor, body: LabRunCreate, idempotency_key: str) -> dict:
        for permission in MODE_PERMISSIONS[body.mode]:
            if permission not in actor.permissions:
                raise permission_error(permission)
        request_hash = digest(body.model_dump())
        with self.connections._lock:
            prior = self.db.lab_run_by_key(self.db._store.conn, actor.tenant_id, actor.principal_id, idempotency_key)
        if prior is not None:
            if prior[0] != request_hash:
                raise error(409, "idempotency_conflict", "This Idempotency-Key was used for a different lab request")
            return {**prior[1], "replayed": True}
        with self.connections._lock:
            conn = self.db._store.conn
            doc = self.connections._load(conn, actor, body.connection_id)
            view = self.connections.view(conn, doc)
        capability, payload = body.capability, dict(body.input)
        if body.mode == "execute" and body.preview_run_id and capability is None and not body.preset:
            capability = self.get(actor, body.preview_run_id)["capability"]
        if body.preset:
            table = presets(doc["test_resources"])
            if body.preset not in table:
                raise error(422, "unknown_preset", "Unknown lab preset", available=sorted(table))
            preset_capability, preset_input = table[body.preset]
            if capability not in (None, preset_capability):
                raise error(422, "preset_capability_mismatch", "The preset is for a different capability")
            capability, payload = preset_capability, {**preset_input, **payload}
        run = {"id": "lab_" + uuid4().hex[:20], "tenant_id": actor.tenant_id, "actor_id": actor.principal_id,
               "connection_id": doc["id"], "connection_revision": doc["revision"],
               "account_id": (doc.get("account") or {}).get("id"), "environment": doc["environment"],
               "adapter": doc["adapter"], "website_id": doc["website"]["id"], "mode": body.mode,
               "capability": capability, "preset": body.preset, "input": payload,
               "check_run_id": (doc.get("last_check") or {}).get("id"),
               "customer_ref": doc["test_resources"]["customer_id"], "created_at": utcnow(), "status": "running"}
        run["idempotency_key"] = idempotency_key
        started = time.monotonic()
        if body.mode == "inspect":
            run.update(status="completed", inspection={"website": view["website"], "state": view["state"],
                                                       "readiness": view["readiness"],
                                                       "last_check": view["last_check"]})
        else:
            self._capability_ready(doc, view, capability, body.mode)
            getattr(self, "_" + body.mode)(actor, doc, run, body, capability, payload)
        run["latency_ms"] = round((time.monotonic() - started) * 1000)
        run["finished_at"] = utcnow()
        with self.db.tx() as conn:
            prior = self.db.lab_run_by_key(conn, actor.tenant_id, actor.principal_id, idempotency_key)
            if prior is not None:
                if prior[0] != request_hash:
                    raise error(409, "idempotency_conflict", "This Idempotency-Key was used for a different lab request")
                return {**prior[1], "replayed": True}
            self.db.insert_lab_run(conn, run, idempotency_key, request_hash)
        return run

    def _capability_ready(self, doc: dict, view: dict, capability: str | None, mode: str) -> None:
        adapter = implemented(doc["adapter"]["id"], doc["adapter"]["version"])
        contract = adapter.capability(capability) if adapter and capability else None
        if contract is None:
            raise error(422, "capability_required", "Choose a capability the adapter offers")
        if mode == "read" and not contract.read_only:
            raise error(422, "read_mode_requires_read_capability", "Use preview for a write capability")
        if mode in ("preview", "execute") and contract.read_only:
            raise error(422, "write_mode_requires_write_capability", "Use read for a read capability")
        state = next(r for r in view["readiness"] if r["capability"] == capability)
        if state["state"] != "enabled":
            raise error(409, "capability_not_enabled", "This capability is not enabled on this connection",
                        readiness=state)
        if self.registry.bound_connection(doc["tenant_id"], capability) != doc["id"]:
            raise error(409, "capability_not_bound_here", "The capability is not served by this connection")

    def _agent_for(self, doc: dict):
        agent = self._agent(doc["tenant_id"], doc["test_resources"]["customer_id"])
        if agent is None:
            raise error(409, "test_customer_unavailable",
                        "No demo agent principal acts for this connection's test customer")
        return agent

    @staticmethod
    def _intent_key(run: dict) -> str:
        """Stable for the lab request, so a lab retry is an intent replay and never a new intent."""
        return "lab." + digest([run["tenant_id"], run["actor_id"], run["idempotency_key"]])[:48]

    def _submit(self, run: dict, agent, capability: str, payload: dict, key: str,
                plan_only: bool = False) -> dict | None:
        try:
            return self.engine.create(agent, IntentRequest(capability=capability, input=payload), key,
                                      self.enabled(run["tenant_id"]), plan_only=plan_only)
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {"code": "refused", "message": str(exc.detail)}
            run.update(status="refused", error={"code": detail.get("code", "refused"),
                                                "message": detail.get("message", ""), "http_status": exc.status_code})
            return None

    def _record_intent(self, run: dict, out: dict, key: str | None = None) -> None:
        run["intent"] = {"id": out["id"], "status": out["status"], **({"idempotency_key": key} if key else {})}
        run["policy_version"] = out.get("policy_version")
        run["bound_connector"] = self.registry.bound_connection(run["tenant_id"], run["capability"])
        receipt = out.get("receipt")
        if receipt:
            run["receipt"] = receipt
            run["verification"] = {"kind": receipt["verification"], "verified_at": receipt["verified_at"],
                                   "provider": receipt["provider"]}
            run["operation_id"] = receipt.get("operation_id")

    def _read(self, actor, doc, run, body, capability, payload):
        key = self._intent_key(run)
        out = self._submit(run, self._agent_for(doc), capability, payload, key)
        if out is None:
            return
        self._record_intent(run, out, key)
        run["result"] = out.get("result")
        run["status"] = "completed" if out["status"] == "succeeded" else out["status"]
        if out["status"] == "needs_input":
            run["error"] = {"code": "needs_input", "message": "The capability needs more input"}

    def _preview(self, actor, doc, run, body, capability, payload):
        policy = self.engine.policy(actor)
        if not policy.get("require_return_approval"):
            raise error(409, "preview_would_execute",
                        "Tenant policy executes returns without approval, so a preview cannot be side-effect free")
        key = self._intent_key(run)
        out = self._submit(run, self._agent_for(doc), capability, payload, key, plan_only=True)
        if out is None:
            return
        self._record_intent(run, out, key)
        if out["status"] == "pending_approval":
            run.update(status="planned", plan=out["plan"], plan_hash=out["approval"]["plan_hash"],
                       approval_expires_at=out["approval"]["expires_at"], provider_writes_expected=0)
        elif out["status"] in ("needs_input", "denied", "failed"):
            run.update(status="refused", error=out.get("result") or {"code": out["status"]})
            run["error"].setdefault("code", out["status"])
        else:
            run.update(status="unexpected", error={"code": "preview_not_pending",
                                                   "message": f"The engine returned {out['status']}"})

    def _execute(self, actor, doc, run, body, capability, payload):
        if not body.preview_run_id or not body.plan_hash:
            raise error(422, "preview_required", "Execute approves a preview: give preview_run_id and plan_hash")
        preview = self.get(actor, body.preview_run_id)
        if preview["mode"] != "preview" or preview["connection_id"] != doc["id"] or preview["status"] != "planned":
            raise error(409, "preview_not_executable", "That run is not a planned preview on this connection")
        if preview["capability"] != capability:
            raise error(409, "preview_capability_mismatch", "The preview is for a different capability")
        if preview["connection_revision"] != doc["revision"]:
            raise error(409, "stale_binding_revision", "The connection changed after the preview; preview again",
                        preview_revision=preview["connection_revision"], current_revision=doc["revision"])
        if preview["plan_hash"] != body.plan_hash:
            raise error(409, "plan_hash_mismatch", "plan_hash does not match the previewed plan")
        run["preview_run_id"] = preview["id"]
        run["input"] = preview["input"]
        intent_id = preview["intent"]["id"]
        try:
            self.engine.approve(actor, intent_id, ApprovalRequest(decision="approve", plan_hash=body.plan_hash))
            out = self.engine.get(actor, intent_id)
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {"code": "refused", "message": str(exc.detail)}
            run["intent"] = {"id": intent_id}
            run.update(status="refused", error={"code": detail.get("code", "refused"),
                                                "message": detail.get("message", ""), "http_status": exc.status_code})
            return
        self._record_intent(run, out)
        if out["status"] == "succeeded" and run.get("receipt", {}).get("verification") == "verified":
            run.update(status="verified", gateway_verified_operations=1)
        elif out["status"] == "verification_pending":
            run.update(status="verification_pending",
                       uncertainty="The provider outcome is unknown; it is being reconciled by operation key")
        else:
            run.update(status="failed", error=out.get("result") or {"code": out["status"]})
