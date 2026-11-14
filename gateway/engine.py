"""Deterministic business workflows with authorization outside model control."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import time
from uuid import uuid4
from fastapi import HTTPException
from pydantic import ValidationError
from .auth import Principal, DEMO_PRINCIPALS
from .config import Settings
from .commerce import (AmbiguousOutcome, CommerceContext, ConnectorError, ConnectorRegistry,
                       ConnectorUnavailable, InvalidEvidence, KnownRejection, ProductQuery, ReturnRequest,
                       SafePreDispatchFailure, owned, verify_return)
from .commerce.demo import demo_factories
from .company import load_profiles
from .db import Store, canonical, utcnow
from .workflows.lifecycle import TERMINAL
from .models import INPUT_MODELS, REQUIRED_FIELDS, IntentRequest, ApprovalRequest, PolicyPatch


# Operation states after which nothing more reaches the provider. Replace with


def digest(value) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def api_error(status: int, code: str, message: str):
    return HTTPException(status, detail={"code": code, "message": message})


UNRESOLVED = ("order_operation_unresolved",
              "An earlier operation on this order is not resolved yet; reconcile it before planning another")


class Engine:
    def __init__(self, store: Store, settings: Settings, registry: ConnectorRegistry | None = None):
        self.store, self.settings = store, settings
        # Every read, write and verification goes through the tenant's own connectors.
        self.registry = registry or ConnectorRegistry.from_profiles(load_profiles(None).values(), demo_factories(store))

    def capabilities(self, actor: Principal) -> dict:
        with self.store.tx() as conn:
            tenant = conn.execute("SELECT * FROM tenants WHERE id=?", (actor.tenant_id,)).fetchone()
            policy = json.loads(tenant["policy"])
        texts = {
            "products.search": ("Search products", "Find products by name or description, optionally within a price limit."),
            "orders.track": ("Track an order", "Read delivery information for an order owned by the delegated customer."),
            "returns.create": ("Create a return", "Create a return for an eligible order within customer and business constraints."),
        }
        capabilities = []
        for cid, model in INPUT_MODELS.items():
            if actor.role == "agent" and cid not in actor.scopes:
                continue
            schema = model.model_json_schema()
            schema["required"] = REQUIRED_FIELDS[cid]
            capabilities.append({"id": cid, "title": texts[cid][0], "description": texts[cid][1],
                                 "input_schema": schema, "read_only": cid != "returns.create",
                                 "requires_approval": cid == "returns.create" and policy["require_return_approval"],
                                 "version": "1"})
        return {"business": {"id": tenant["id"], "name": tenant["name"]}, "capabilities": capabilities}

    def policy(self, actor: Principal) -> dict:
        with self.store.tx() as conn:
            return json.loads(conn.execute("SELECT policy FROM tenants WHERE id=?", (actor.tenant_id,)).fetchone()[0])

    def patch_policy(self, actor: Principal, patch: PolicyPatch) -> dict:
        with self.store.tx() as conn:
            policy = json.loads(conn.execute("SELECT policy FROM tenants WHERE id=?", (actor.tenant_id,)).fetchone()[0])
            if patch.version != policy["version"]:
                raise api_error(409, "policy_version_conflict", "Reload the current policy before saving")
            updates = patch.model_dump(exclude_none=True, exclude={"version"})
            if updates:
                policy.update(updates)
                policy["version"] += 1
                conn.execute("UPDATE tenants SET policy=? WHERE id=?", (canonical(policy), actor.tenant_id))
                conn.execute("DELETE FROM read_cache WHERE tenant_id=?", (actor.tenant_id,))
            return policy

    @staticmethod
    def _event(conn, doc: dict, kind: str, data: dict | None = None):
        conn.execute("INSERT INTO events(tenant_id,intent_id,type,created_at,data) VALUES (?,?,?,?,?)",
                     (doc["tenant_id"], doc["id"], kind, utcnow(), canonical(data or {})))

    @staticmethod
    def _save(conn, doc: dict):
        doc["updated_at"] = utcnow()
        conn.execute("UPDATE intents SET status=?,document=? WHERE id=? AND tenant_id=?",
                     (doc["status"], canonical(doc), doc["id"], doc["tenant_id"]))

    @staticmethod
    def _output(conn, doc: dict) -> dict:
        # The agent never receives credentials, other customers, or connector internals.
        public = {k: v for k, v in doc.items() if k not in {"tenant_id", "principal_id", "customer_id", "note"}}
        rows = conn.execute("SELECT * FROM events WHERE tenant_id=? AND intent_id=? ORDER BY id",
                            (doc["tenant_id"], doc["id"])).fetchall()
        public["events"] = [{"id": str(r["id"]), "type": r["type"], "created_at": r["created_at"],
                             "data": json.loads(r["data"])} for r in rows]
        return public

    @staticmethod
    def _load(conn, actor: Principal, intent_id: str) -> dict:
        row = conn.execute("SELECT * FROM intents WHERE id=? AND tenant_id=?", (intent_id, actor.tenant_id)).fetchone()
        if not row or (actor.role == "agent" and
                       (row["principal_id"] != actor.principal_id or row["customer_id"] != actor.customer_id)):
            raise api_error(404, "not_found", "Intent not found")
        doc = json.loads(row["document"])
        if actor.role == "agent":
            if doc["capability"] not in actor.scopes:
                raise api_error(403, "scope_required", "Credential does not authorize this capability")
            protected_order_data = (
                doc["capability"] in {"orders.track", "returns.create"}
                and (doc["plan"] is not None or doc["receipt"] is not None
                     or (doc["result"] is not None and doc["status"] != "needs_input"))
            )
            if protected_order_data:
                owned = conn.execute(
                    "SELECT 1 FROM orders WHERE tenant_id=? AND id=? AND customer_id=?",
                    (actor.tenant_id, doc["input"].get("order_id"), actor.customer_id),
                ).fetchone()
                if not owned:
                    raise api_error(404, "not_found", "Intent not found")
        return doc

    def get(self, actor: Principal, intent_id: str) -> dict:
        with self.store.tx() as conn:
            return self._output(conn, self._load(conn, actor, intent_id))

    def list(self, actor: Principal) -> dict:
        with self.store.tx() as conn:
            rows = conn.execute("SELECT document FROM intents WHERE tenant_id=? ORDER BY created_at DESC LIMIT 200",
                                (actor.tenant_id,)).fetchall()
            return {"items": [self._output(conn, json.loads(r[0])) for r in rows]}

    def _deny(self, conn, doc, code, message):
        doc.update(status="denied", error={"code": code, "message": message}, result=None)
        self._event(conn, doc, "policy.denied", {"code": code, "message": message})
        self._save(conn, doc)

    @staticmethod
    def _ctx(doc) -> CommerceContext:
        # Tenant and customer come from the authenticated principal, never from intent text.
        return CommerceContext(tenant_id=doc["tenant_id"], customer_id=doc["customer_id"])

    def _connectors(self, tenant_id: str):
        return self.registry.tenant(tenant_id)

    def _facts(self, doc, *, read: bool, evidence: bool = True) -> dict:
        """The connector reads this intent needs, taken outside the gateway transaction.

        The company's connector, not a gateway table, is the source of ownership and
        eligibility facts, so no database lock is held across a provider call.
        """
        ctx = self._ctx(doc)
        try:
            reader = self._connectors(doc["tenant_id"]).reader(doc["capability"])
            if doc["capability"] == "products.search":
                if not read:
                    return {}
                return {"products": reader.search_products(ctx, ProductQuery(
                    query=doc["input"].get("query", ""), max_price_cents=doc["input"].get("max_price_cents")))}
            facts = {"evidence": reader.order_evidence(ctx, doc["input"]["order_id"])} if evidence else {}
            if read:
                facts["order"] = reader.get_order(ctx, doc["input"]["order_id"])
            return facts
        except (ConnectorUnavailable, ConnectorError) as exc:
            raise api_error(503, "connector_unavailable",
                            "The company's commerce connector is unavailable; nothing was planned") from exc

    def _replay(self, conn, actor: Principal, idempotency_key: str, request_hash: str) -> dict | None:
        existing = conn.execute("SELECT * FROM intents WHERE tenant_id=? AND principal_id=? AND idempotency_key=?",
                                (actor.tenant_id, actor.principal_id, idempotency_key)).fetchone()
        if not existing:
            return None
        # A replay is a protected read, not an authorization shortcut.
        existing_doc = self._load(conn, actor, existing["id"])
        if existing["request_hash"] != request_hash:
            raise api_error(409, "idempotency_conflict", "This key was already used for a different request")
        return self._output(conn, existing_doc)

    def _cache_key(self, doc, policy) -> str:
        # A result read from one connector must never be served after the capability is rebound.
        tenant = self._connectors(doc["tenant_id"])
        reader = tenant.descriptors[tenant.binding(doc["capability"], "read")]
        return digest({"tenant": doc["tenant_id"], "customer": doc["customer_id"], "capability": doc["capability"],
                       "input": doc["input"], "policy_version": policy["version"],
                       "read_connector": reader.id, "read_fingerprint": reader.fingerprint})

    def _cached_read(self, conn, doc, policy) -> dict | None:
        now_epoch = time.time()
        conn.execute("DELETE FROM read_cache WHERE expires_at<=?", (now_epoch,))
        hit = conn.execute("SELECT data FROM read_cache WHERE key=? AND tenant_id=? AND expires_at>?",
                           (self._cache_key(doc, policy), doc["tenant_id"], now_epoch)).fetchone()
        return json.loads(hit[0]) if hit else None

    @staticmethod
    def _return_request(operation) -> ReturnRequest:
        return ReturnRequest(order_id=operation["order_id"], reason=operation["reason"],
                             fee_cents=operation["fee_cents"], currency=operation.get("currency", "USD"),
                             operation_key=operation["idempotency_key"])

    def _operation_verifier(self, operation):
        """The verifier the operation was prepared for; an operation older than pinning has none."""
        tenant = self._connectors(operation["tenant_id"])
        pin = operation.get("connector_pin")
        return tenant.pinned_verifier(pin) if pin else tenant.verifier("returns.create")

    def _operation_provider(self, operation) -> str:
        """The provider the company's profile declares for the connector that verified the operation."""
        tenant = self._connectors(operation["tenant_id"])
        pin = operation.get("connector_pin")
        verify = pin["verify"] if pin else tenant.binding("returns.create", "verify")
        return tenant.descriptors[verify].provider

    @staticmethod
    def _plan_hash(doc):
        return digest({key: doc[key] for key in (
            "plan", "tenant_id", "customer_id", "principal_id", "input", "constraints")})

    @staticmethod
    def _unresolved_operation(conn, tenant_id: str, order_id: str, prepared_before: str | None = None) -> bool:
        """Whether an earlier operation on this order may still reach or have reached the provider."""
        query = ("SELECT 1 FROM operations WHERE tenant_id=? AND json_extract(request, '$.order_id')=?"
                 f" AND state NOT IN ({','.join('?' * len(TERMINAL))})")
        params = [tenant_id, order_id, *sorted(TERMINAL)]
        if prepared_before:
            query += " AND rowid < (SELECT rowid FROM operations WHERE id=?)"
            params.append(prepared_before)
        return conn.execute(query, params).fetchone() is not None

    def _check_return(self, conn, doc, policy, evidence) -> tuple[str, str] | None:
        delegation_valid = any(p.tenant_id == doc["tenant_id"] and p.principal_id == doc["principal_id"]
                               and p.customer_id == doc["customer_id"] and p.role == "agent"
                               and doc["capability"] in p.scopes for p in DEMO_PRINCIPALS.values())
        if not delegation_valid:
            return ("delegation_revoked", "The original customer delegation is no longer authorized")
        try:
            if not self._connectors(doc["tenant_id"]).available(doc["capability"]):
                raise ConnectorUnavailable(doc["capability"])
        except ConnectorUnavailable:
            return ("connector_unavailable", "The company has no usable write and verify connector for this capability")
        if not owned(self._ctx(doc), evidence):
            return ("resource_not_accessible", "Order is unavailable to this customer")
        if evidence.status != "delivered" or not evidence.delivered_at:
            return ("order_not_delivered", "Only delivered orders are eligible for this workflow")
        try:
            delivered_at = datetime.fromisoformat(evidence.delivered_at)
        except ValueError:
            delivered_at = None
        if delivered_at is None or delivered_at.tzinfo is None:
            # An unusable delivery timestamp is not evidence of eligibility.
            return ("provider_evidence_invalid", "The company's delivery evidence for this order is unusable")
        age = datetime.now(timezone.utc) - delivered_at
        if age > timedelta(days=policy["return_window_days"]):
            return ("return_window_closed", "The order is outside the business return window")
        if policy["return_fee_cents"] > doc["constraints"]["max_fee_cents"]:
            return ("fee_constraint_exceeded", "The return fee exceeds the customer's authorized maximum")
        if self._unresolved_operation(conn, doc["tenant_id"], doc["input"]["order_id"]):
            return UNRESOLVED
        if evidence.return_exists:
            return ("return_already_exists", "A return already exists for this order")
        return None

    def create(self, actor: Principal, req: IntentRequest, idempotency_key: str,
               enabled_capabilities: frozenset[str] | None = None) -> dict:
        if req.capability not in actor.scopes:
            raise api_error(403, "scope_required", "Credential does not authorize this capability")
        try:
            validated_input = INPUT_MODELS[req.capability].model_validate(req.input).model_dump(exclude_none=True)
        except ValidationError as exc:
            raise HTTPException(422, detail={"code": "invalid_input", "errors": exc.errors(include_url=False, include_context=False, include_input=False)})
        request_hash = digest({**req.model_dump(), "input": validated_input})
        operation = None
        stub = {"tenant_id": actor.tenant_id, "customer_id": actor.customer_id,
                "capability": req.capability, "input": validated_input}
        with self.store.tx() as conn:
            replay = self._replay(conn, actor, idempotency_key, request_hash)
            if replay is not None:
                return replay
            if enabled_capabilities is not None and req.capability not in enabled_capabilities:
                raise api_error(403, "capability_not_enabled", "This capability is not enabled for the company")
            policy = json.loads(conn.execute("SELECT policy FROM tenants WHERE id=?", (actor.tenant_id,)).fetchone()[0])
        complete = all(field in validated_input for field in REQUIRED_FIELDS[req.capability])
        reads_an_order = req.capability in {"orders.track", "returns.create"}
        facts = self._facts(stub, read=False) if complete and reads_an_order else {}
        cached = None
        if complete and req.capability != "returns.create" and (not reads_an_order or owned(self._ctx(stub), facts.get("evidence"))):
            # Ownership is established from the company's evidence before any cached read is served.
            with self.store.tx() as conn:
                cached = self._cached_read(conn, stub, policy)
            if cached is None:
                facts.update(self._facts(stub, read=True, evidence=False))
        with self.store.tx() as conn:
            replay = self._replay(conn, actor, idempotency_key, request_hash)
            if replay is not None:
                return replay
            # The policy may have changed while the company was read; plan against the current one.
            policy = json.loads(conn.execute("SELECT policy FROM tenants WHERE id=?", (actor.tenant_id,)).fetchone()[0])
            now = utcnow()
            doc = {"id": "int_" + uuid4().hex, "tenant_id": actor.tenant_id, "principal_id": actor.principal_id,
                   "customer_id": actor.customer_id, "capability": req.capability, "status": "needs_input",
                   "input": validated_input, "constraints": req.constraints.model_dump(), "note": req.note,
                   "created_at": now, "updated_at": now, "plan": None, "policy_version": policy["version"],
                   "approval": None, "result": None, "receipt": None, "error": None}
            conn.execute("INSERT INTO intents VALUES (?,?,?,?,?,?,?,?,?,?)", (
                doc["id"], actor.tenant_id, actor.principal_id, actor.customer_id, idempotency_key,
                request_hash, req.capability, doc["status"], canonical(doc), now))
            self._event(conn, doc, "intent.received", {"capability": req.capability})
            missing = [field for field in REQUIRED_FIELDS[req.capability] if field not in validated_input]
            if missing:
                doc["result"] = {"missing_fields": missing, "message": "Submit the completed input with a new idempotency key"}
                self._event(conn, doc, "input.required", {"missing_fields": missing})
                self._save(conn, doc)
                return self._output(conn, doc)
            if req.capability in {"orders.track", "returns.create"} and not owned(self._ctx(doc), facts.get("evidence")):
                self._deny(conn, doc, "resource_not_accessible", "Order is unavailable to this customer")
                return self._output(conn, doc)
            self._event(conn, doc, "authorization.allowed", {"capability": req.capability})
            if req.capability != "returns.create":
                self._read(conn, doc, policy, cached, facts)
                return self._output(conn, doc)
            violation = self._check_return(conn, doc, policy, facts.get("evidence"))
            if violation:
                self._deny(conn, doc, *violation)
                return self._output(conn, doc)
            doc["plan"] = {"capability": req.capability, "action": "create_return", "order_id": validated_input["order_id"],
                           "fee_cents": policy["return_fee_cents"], "currency": "USD", "policy_version": policy["version"],
                           "verification": "Read the provider return by the server-issued operation key"}
            plan_hash = self._plan_hash(doc)
            self._event(conn, doc, "plan.created", {"plan_hash": plan_hash, "policy_version": policy["version"]})
            if policy["require_return_approval"]:
                doc["status"] = "pending_approval"
                doc["approval"] = {"id": "apr_" + uuid4().hex, "status": "pending", "plan_hash": plan_hash,
                                   "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=self.settings.approval_ttl_seconds)).isoformat()}
                self._event(conn, doc, "approval.required", {"plan_hash": plan_hash})
                self._save(conn, doc)
            else:
                operation = self._prepare_operation(conn, doc)
            response = self._output(conn, doc)
        if operation:
            return self._execute(actor, doc["id"], operation)
        return response

    def _read(self, conn, doc, policy, cached, facts):
        # Ownership and credential scopes were checked before this lookup.
        if cached is not None:
            result = cached
            self._event(conn, doc, "cache.hit", {"ttl_seconds": self.settings.cache_ttl_seconds})
        else:
            if doc["capability"] == "products.search":
                result = {"products": [product.model_dump() for product in facts["products"]]}
            elif facts.get("order") is None:
                self._deny(conn, doc, "resource_not_accessible", "Order is unavailable to this customer")
                return
            else:
                result = {"order": {k: v for k, v in facts["order"].model_dump().items() if k != "customer_id"}}
            result["as_of"] = utcnow()
            result["freshness_ttl_seconds"] = self.settings.cache_ttl_seconds
            conn.execute("INSERT OR REPLACE INTO read_cache VALUES (?,?,?,?)",
                         (self._cache_key(doc, policy), doc["tenant_id"], canonical(result),
                          time.time() + self.settings.cache_ttl_seconds))
            self._event(conn, doc, "cache.miss", {})
        tenant = self._connectors(doc["tenant_id"])
        doc.update(status="succeeded", result=result, receipt={"id": "rcpt_" + uuid4().hex,
                   "verification": "cached_read" if cached is not None else "authoritative_read", "verified_at": utcnow(),
                   "provider": tenant.descriptors[tenant.binding(doc["capability"], "read")].provider,
                   "as_of": result["as_of"]})
        self._event(conn, doc, "intent.succeeded", {"verification": doc["receipt"]["verification"]})
        self._save(conn, doc)

    def _prepare_operation(self, conn, doc) -> dict:
        # The durable worker reads this shape, including the connector pin, straight off the operation.
        operation = {"id": "op_" + uuid4().hex, "tenant_id": doc["tenant_id"], "customer_id": doc["customer_id"],
                     "order_id": doc["input"]["order_id"], "reason": doc["input"]["reason"],
                     "fee_cents": doc["plan"]["fee_cents"], "currency": doc["plan"]["currency"],
                     "connector_pin": self._connectors(doc["tenant_id"]).pin(doc["capability"])}
        operation["idempotency_key"] = operation["id"]
        now = utcnow()
        conn.execute("INSERT INTO operations VALUES (?,?,?,?,?,?,?,?,?)", (
            operation["id"], doc["tenant_id"], doc["id"], operation["idempotency_key"], "prepared",
            canonical(operation), None, now, now))
        # Persist an ambiguous status BEFORE the external side-effect boundary.
        doc["status"] = "verification_pending"
        doc["error"] = {"code": "operation_in_progress", "message": "The operation is prepared; a provider result must be verified"}
        self._event(conn, doc, "operation.prepared", {"operation_id": operation["id"]})
        self._save(conn, doc)
        return operation

    def approve(self, actor: Principal, intent_id: str, req: ApprovalRequest) -> dict:
        operation = None
        with self.store.tx() as conn:
            pending = self._load(conn, actor, intent_id)
        # A denial needs no provider call, so an outage can never hold a pending plan open.
        evidence = (self._facts(pending, read=False).get("evidence")
                    if req.decision == "approve" and pending["capability"] == "returns.create"
                    and pending["status"] == "pending_approval" else None)
        with self.store.tx() as conn:
            doc = self._load(conn, actor, intent_id)
            approval = doc.get("approval")
            if not approval or req.plan_hash != approval["plan_hash"]:
                raise api_error(409, "approval_mismatch", "Approval must reference the exact stored plan hash")
            if doc["status"] != "pending_approval":
                expected_status = "approved" if req.decision == "approve" else "denied"
                if approval["status"] == expected_status:
                    return self._output(conn, doc)
                raise api_error(409, "approval_not_pending", "This plan no longer accepts an approval decision")
            if req.decision == "deny":
                approval["status"] = "denied"
                self._event(conn, doc, "approval.denied", {"operator_id": actor.principal_id, "plan_hash": req.plan_hash})
                self._deny(conn, doc, "operator_denied", "The business operator declined this plan")
                return self._output(conn, doc)
            if self._plan_hash(doc) != approval["plan_hash"]:
                approval["status"] = "invalidated"
                self._deny(conn, doc, "plan_changed", "The approved plan changed; submit a new request")
                return self._output(conn, doc)
            if datetime.now(timezone.utc) >= datetime.fromisoformat(approval["expires_at"]):
                approval["status"] = "expired"
                self._deny(conn, doc, "approval_expired", "Request a fresh plan with a new idempotency key")
                return self._output(conn, doc)
            policy = json.loads(conn.execute("SELECT policy FROM tenants WHERE id=?", (actor.tenant_id,)).fetchone()[0])
            if policy["version"] != doc["policy_version"]:
                approval["status"] = "stale"
                self._deny(conn, doc, "policy_changed", "Policy changed; submit a new request to review the current plan")
                return self._output(conn, doc)
            violation = self._check_return(conn, doc, policy, evidence)
            if violation:
                approval["status"] = "invalidated"
                self._deny(conn, doc, *violation)
                return self._output(conn, doc)
            approval["status"] = "approved"
            self._event(conn, doc, "approval.granted", {"operator_id": actor.principal_id, "plan_hash": req.plan_hash})
            operation = self._prepare_operation(conn, doc)
        return self._execute(actor, intent_id, operation)

    def _execute(self, actor, intent_id, operation):
        with self.store.tx() as conn:
            # Another writer may have prepared an operation on this order since the plan was checked.
            if self._unresolved_operation(conn, operation["tenant_id"], operation["order_id"],
                                          prepared_before=operation["id"]):
                conn.execute("UPDATE operations SET state='aborted',updated_at=? WHERE id=?",
                             (utcnow(), operation["id"]))
                doc = self._load(conn, actor, intent_id)
                self._deny(conn, doc, *UNRESOLVED)
                return self._output(conn, doc)
        ctx, request = CommerceContext(operation["tenant_id"], operation["customer_id"]), self._return_request(operation)
        try:
            # The pinned connector, never the tenant's current binding: no provider switch mid-mutation.
            writer = self._connectors(operation["tenant_id"]).pinned_writer(operation["connector_pin"])
            # Provider response alone is insufficient: read the resource back.
            writer.create_return(ctx, request)
        except ConnectorUnavailable:
            return self._operation_failed(actor, intent_id, operation, "connector_unavailable",
                                          "The pinned connector is no longer available; nothing was dispatched",
                                          state="aborted")
        except SafePreDispatchFailure:
            return self._operation_failed(actor, intent_id, operation, "provider_unreachable",
                                          "The request never reached the provider; nothing was committed",
                                          state="aborted")
        except KnownRejection:
            return self._operation_failed(actor, intent_id, operation, "provider_conflict",
                                          "The provider rejected this operation without committing a new return",
                                          state="failed")
        except AmbiguousOutcome:
            return self._needs_verification(actor, intent_id, operation, "provider_timeout",
                                            "Provider response was lost; reconcile before any further write")
        except Exception:
            # Unclassified transport/provider errors are ambiguous, never safe to replay.
            return self._needs_verification(actor, intent_id, operation, "provider_error",
                                            "Provider outcome is unknown; reconcile before any further write")
        return self.reconcile(actor, intent_id, automatic=True)

    def _needs_verification(self, actor, intent_id, operation, reason, message):
        with self.store.tx() as conn:
            doc = self._load(conn, actor, intent_id)
            doc["error"] = {"code": "provider_outcome_unknown", "message": message}
            conn.execute("UPDATE operations SET state='unknown',updated_at=? WHERE id=?", (utcnow(), operation["id"]))
            self._event(conn, doc, "verification.required", {"operation_id": operation["id"], "reason": reason})
            self._save(conn, doc)
            return self._output(conn, doc)

    def _operation_failed(self, actor, intent_id, operation, code, message, *, state):
        with self.store.tx() as conn:
            doc = self._load(conn, actor, intent_id)
            doc.update(status="failed", error={"code": code, "message": message})
            conn.execute("UPDATE operations SET state=?,updated_at=? WHERE id=?", (state, utcnow(), operation["id"]))
            self._event(conn, doc, "operation.failed", {"code": code})
            self._save(conn, doc)
            return self._output(conn, doc)

    def reconcile(self, actor: Principal, intent_id: str, automatic: bool = False) -> dict:
        with self.store.tx() as conn:
            doc = self._load(conn, actor, intent_id)
            if doc["status"] == "succeeded":
                return self._output(conn, doc)
            if doc["status"] != "verification_pending":
                raise api_error(409, "not_reconcilable", "Only ambiguous operations can be reconciled")
            row = conn.execute("SELECT * FROM operations WHERE tenant_id=? AND intent_id=?",
                               (actor.tenant_id, intent_id)).fetchone()
            operation = json.loads(row["request"])
        # Reconciliation uses the operation's own customer, not the operator's empty one.
        ctx, request = CommerceContext(operation["tenant_id"], operation["customer_id"]), self._return_request(operation)
        result, mismatch = None, False
        try:
            verifier = self._operation_verifier(operation)
            found = verifier.find_return(ctx, request.operation_key)
            result = verify_return(ctx, request, found).model_dump(exclude_none=True) if found is not None else None
        except InvalidEvidence:
            mismatch = True
        except Exception:
            # An unavailable verifier proves nothing; only an authoritative lookup can.
            result = None
        with self.store.tx() as conn:
            doc = self._load(conn, actor, intent_id)
            if doc["status"] == "succeeded":
                return self._output(conn, doc)
            if mismatch:
                doc["error"] = {"code": "verification_mismatch", "message": "Provider result does not satisfy the approved plan; operator review is required"}
                self._event(conn, doc, "verification.mismatch", {"operation_id": operation["id"]})
                self._save(conn, doc)
                return self._output(conn, doc)
            if not result:
                doc["error"] = {"code": "verification_unavailable", "message": "No authoritative result is available; no write was retried"}
                self._event(conn, doc, "verification.pending", {"operation_id": operation["id"]})
                self._save(conn, doc)
                return self._output(conn, doc)
            doc.update(status="succeeded", error=None, result=result,
                       receipt={"id": "rcpt_" + uuid4().hex, "operation_id": operation["id"], "verification": "verified",
                                "verified_at": utcnow(), "resource": result,
                                "provider": self._operation_provider(operation)})
            conn.execute("UPDATE operations SET state='verified',provider_ref=?,updated_at=? WHERE id=?",
                         (result["return_id"], utcnow(), operation["id"]))
            conn.execute("DELETE FROM read_cache WHERE tenant_id=?", (actor.tenant_id,))
            self._event(conn, doc, "operation.verified", {"operation_id": operation["id"], "return_id": result["return_id"], "automatic": automatic})
            self._event(conn, doc, "intent.succeeded", {"verification": "verified"})
            self._save(conn, doc)
            return self._output(conn, doc)

    def metrics(self, actor: Principal) -> dict:
        with self.store.tx() as conn:
            counts = dict(conn.execute("SELECT status,COUNT(*) FROM intents WHERE tenant_id=? GROUP BY status", (actor.tenant_id,)).fetchall())
            caps = dict(conn.execute("SELECT capability,COUNT(*) FROM intents WHERE tenant_id=? GROUP BY capability", (actor.tenant_id,)).fetchall())
            events = dict(conn.execute("SELECT type,COUNT(*) FROM events WHERE tenant_id=? AND type IN ('cache.hit','cache.miss') GROUP BY type", (actor.tenant_id,)).fetchall())
            writes = conn.execute("SELECT COUNT(*) FROM returns WHERE tenant_id=?", (actor.tenant_id,)).fetchone()[0]
            return {"total_intents": sum(counts.values()), "successful_intents": counts.get("succeeded", 0),
                    "pending_approvals": counts.get("pending_approval", 0), "verification_pending": counts.get("verification_pending", 0),
                    "denied_intents": counts.get("denied", 0), "failed_intents": counts.get("failed", 0),
                    "cache_hits": events.get("cache.hit", 0), "cache_misses": events.get("cache.miss", 0),
                    "connector_writes": writes, "by_status": counts, "by_capability": caps}
