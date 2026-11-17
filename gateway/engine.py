"""Deterministic business workflows with authorization outside model control."""
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
import hashlib
import time
from uuid import uuid4
from fastapi import HTTPException
from pydantic import ValidationError
from .auth import Principal, DEMO_PRINCIPALS
from .config import Settings
from .commerce import (ACCESS_CODES, AmbiguousOutcome, CommerceContext, ConnectorError, ConnectorRegistry,
                       ConnectorUnavailable, InvalidEvidence, KnownRejection, ProductQuery, ReturnRequest,
                       SafePreDispatchFailure, owned, verify_return)
from .analytics import MAX_INTENTS, summarize
from .db import EngineStore, canonical, utcnow
from .persistence.errors import PolicyVersionConflict
from .workflows.lifecycle import TERMINAL
from .workflows.preflight import HOLD, DispatchFacts
from .observability import current_request_id
from .models import INPUT_MODELS, REQUIRED_FIELDS, IntentRequest, ApprovalRequest, PolicyPatch, WriteControlsUpdate


# Operation states after which nothing more reaches the provider. Replace with


def digest(value) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def api_error(status: int, code: str, message: str, headers: dict[str, str] | None = None):
    return HTTPException(status, detail={"code": code, "message": message}, headers=headers)


# Why the company's connector itself was refused, by the stable code the connector reports
# (gateway.commerce.contract.ACCESS_CODES). None of these names or echoes the credential.
ACCESS_FAILURES = {
    "authorization_required": "The company's connector credential was rejected; the company must reconnect the account",
    "reauthorization_required": "The company's connector credential has expired; the company must reauthorize the account",
    "insufficient_scope": "The company's connector credential is not permitted this call; the company must grant the scope",
    "provider_throttled": "The company's system is throttling requests and processed nothing; try again later",
}
assert set(ACCESS_FAILURES) == ACCESS_CODES
WRITE_NOT_SENT_AGAIN = "; the return was not created and is not resent"
PROVIDER_CONFLICT = "The provider rejected this operation without committing a new return"


def connector_error(exc: Exception, fallback: str) -> HTTPException:
    """A 503 naming why a connector call failed: an access code when the connector reported one."""
    code = getattr(exc, "code", None)
    if code not in ACCESS_CODES:
        return api_error(503, "connector_unavailable", fallback)
    wait = getattr(exc, "retry_after_seconds", None)
    return api_error(503, code, ACCESS_FAILURES[code], {"Retry-After": str(wait)} if wait is not None else None)


# The workflow version operations pin; the durable worker refuses any other.
WORKFLOW_VERSION = "returns.create@1"
# Preflight refusals the worker records on an aborted operation; the intent reports them as a denial.
PREFLIGHT_DENIALS = {
    "delegation_revoked": "The original customer delegation is no longer authorized",
    "approval_mismatch": "The approval no longer matches the plan; submit a new request",
    "approval_expired": "Request a fresh plan with a new idempotency key",
    "policy_changed": "Policy changed; submit a new request to review the current plan",
    "fee_constraint_exceeded": "The return fee exceeds the customer's authorized maximum",
    "resource_not_accessible": "Order is unavailable to this customer",
    "order_not_delivered": "Only delivered orders are eligible for this workflow",
    "provider_evidence_invalid": "The company's delivery evidence for this order is unusable",
    "return_window_closed": "The order is outside the business return window",
    "return_already_exists": "A return already exists for this order",
}

WRITE_CAPABILITIES = frozenset({"returns.create"})
WRITES_DISABLED = "Writes are switched off for this business; reads and reconciliation still work"
UNRESOLVED = ("order_operation_unresolved",
              "An earlier operation on this order is not resolved yet; reconcile it before planning another")


class Engine:
    def __init__(self, store: EngineStore, settings: Settings, registry: ConnectorRegistry,
                 enabled_capabilities: Callable[[str], frozenset[str]] | None = None):
        self.store, self.settings = store, settings
        # The company's capabilities whose connectors are enabled and credentialed now, by tenant.
        self.enabled_capabilities = enabled_capabilities
        # Every read, write and verification goes through the tenant's own connectors.
        self.registry = registry

    def capabilities(self, actor: Principal) -> dict:
        with self.store.tx() as conn:
            tenant = conn.tenant(actor.tenant_id)
            policy = tenant["policy"]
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
            return conn.policy(actor.tenant_id)

    def write_controls(self, actor: Principal) -> dict:
        with self.store.tx() as conn:
            return self._write_controls(conn, actor.tenant_id)

    def set_write_controls(self, actor: Principal, update: WriteControlsUpdate) -> dict:
        with self.store.tx() as conn:
            conn.set_write_control(actor.tenant_id, update.writes_enabled, actor.principal_id)
            return self._write_controls(conn, actor.tenant_id)

    def _write_controls(self, conn, tenant_id: str, lock: bool = False) -> dict:
        control = conn.write_control(tenant_id, lock=lock) or {"writes_enabled": True, "updated_by": None,
                                                               "updated_at": None}
        return {**control, "writes_enabled": self.settings.writes_enabled and control["writes_enabled"],
                "global_writes_enabled": self.settings.writes_enabled,
                "tenant_writes_enabled": control["writes_enabled"]}

    def _require_writes(self, conn, tenant_id: str) -> None:
        if not self._write_controls(conn, tenant_id)["writes_enabled"]:
            raise api_error(503, "writes_disabled", WRITES_DISABLED)

    def patch_policy(self, actor: Principal, patch: PolicyPatch) -> dict:
        with self.store.tx() as conn:
            policy = conn.policy(actor.tenant_id)
            if patch.version != policy["version"]:
                raise api_error(409, "policy_version_conflict", "Reload the current policy before saving")
            updates = patch.model_dump(exclude_none=True, exclude={"version"})
            if updates:
                policy.update(updates)
                policy["version"] += 1
                try:
                    conn.publish_policy(actor.tenant_id, policy, expected_version=patch.version,
                                        published_by=actor.principal_id)
                except PolicyVersionConflict:
                    raise api_error(409, "policy_version_conflict", "Reload the current policy before saving") from None
            return policy

    @staticmethod
    def _event(conn, doc: dict, kind: str, data: dict | None = None):
        conn.append_event(doc["tenant_id"], doc["id"], kind, data or {}, current_request_id())

    @staticmethod
    def _save(conn, doc: dict):
        doc["updated_at"] = utcnow()
        conn.save_intent(doc)

    @staticmethod
    def _output(conn, doc: dict) -> dict:
        # The agent never receives credentials, other customers, or connector internals.
        private = {"tenant_id", "principal_id", "customer_id", "grant_id", "note"}
        public = {k: v for k, v in doc.items() if k not in private}
        public["events"] = conn.events(doc["tenant_id"], doc["id"])
        return public

    @staticmethod
    def _load(conn, actor: Principal, intent_id: str, lock: bool | str = False) -> dict:
        row = conn.intent(actor.tenant_id, intent_id, lock)
        if not row or (actor.role == "agent" and
                       (row["principal_id"] != actor.principal_id or row["customer_id"] != actor.customer_id)):
            raise api_error(404, "not_found", "Intent not found")
        doc = row["document"]
        if actor.role == "agent" and doc["capability"] not in actor.scopes:
            raise api_error(403, "scope_required", "Credential does not authorize this capability")
        return doc

    @staticmethod
    def _protects_order(actor: Principal, doc) -> bool:
        """Whether reading this stored intent would reveal order data the company may have moved."""
        return (actor.role == "agent" and doc["capability"] in {"orders.track", "returns.create"}
                and (doc["plan"] is not None or doc["receipt"] is not None
                     or (doc["result"] is not None and doc["status"] != "needs_input")))

    def _order_access_evidence(self, doc):
        """Ownership evidence for a stored intent's order, from whichever connector can still answer.

        A company with no usable read connector for the order cannot confirm access, so the
        caller fails closed rather than trusting what the gateway stored earlier.
        """
        try:
            tenant = self._connectors(doc["tenant_id"])
            capability = "orders.track" if tenant.available("orders.track") else doc["capability"]
            reader = tenant.reader(capability)
        except ConnectorUnavailable:
            # No configured company, or no connector that can answer: access cannot be confirmed.
            return None
        try:
            return reader.order_evidence(self._ctx(doc), doc["input"]["order_id"])
        except ConnectorError as exc:
            raise connector_error(exc, "The company's commerce connector cannot confirm access to this order") from exc

    def _check_order_access(self, actor: Principal, doc) -> None:
        """Re-check access with the company that owns the order, not with a gateway table."""
        if self._protects_order(actor, doc) and not owned(self._ctx(doc), self._order_access_evidence(doc)):
            raise api_error(404, "not_found", "Intent not found")

    def get(self, actor: Principal, intent_id: str) -> dict:
        with self.store.tx() as conn:
            doc = self._load(conn, actor, intent_id)
        self._check_order_access(actor, doc)
        with self.store.tx() as conn:
            doc = self._load(conn, actor, intent_id)
            if self._settle(conn, doc) != "verified":
                return self._output(conn, doc)
        return self.reconcile(actor, intent_id, automatic=True)

    def list(self, actor: Principal) -> dict:
        with self.store.tx() as conn:
            verified = [doc["id"] for doc in conn.recent_intents(actor.tenant_id, 200)
                        if self._settle(conn, doc) == "verified"]
        for intent_id in verified:
            self.reconcile(actor, intent_id, automatic=True)
        with self.store.tx() as conn:
            return {"items": [self._output(conn, doc) for doc in conn.recent_intents(actor.tenant_id, 200)]}

    def _settle(self, conn, doc) -> str | None:
        """Catch the intent up with an operation the durable worker settled (outbox mode only).

        Applies the same client-facing status the inline path would have, and returns the worker's
        state. A verified operation still needs `reconcile`, which reads the authoritative record.
        """
        if not self.store.queues_dispatch or doc["status"] != "verification_pending":
            return None
        found = conn.operation_state(doc["tenant_id"], doc["id"])
        if found is None:
            return None
        state, error_class = found
        if state == "failed" and error_class in ACCESS_CODES:
            self._fail(conn, doc, error_class, ACCESS_FAILURES[error_class] + WRITE_NOT_SENT_AGAIN)
        elif state == "failed":
            self._fail(conn, doc, "provider_conflict", PROVIDER_CONFLICT)
        elif state == "aborted" and error_class in PREFLIGHT_DENIALS:
            self._deny(conn, doc, error_class, PREFLIGHT_DENIALS[error_class])
        elif state == "aborted" and error_class == "connector_unavailable":
            self._fail(conn, doc, "connector_unavailable", "The pinned connector is no longer available; nothing was dispatched")
        elif state == "aborted":
            self._fail(conn, doc, "provider_unreachable", "The request never reached the provider; nothing was committed")
        elif state == "escalated" and (doc["error"] or {}).get("code") != "verification_mismatch":
            doc["error"] = {"code": "verification_mismatch", "message": "Provider result does not satisfy the approved plan; operator review is required"}
            self._event(conn, doc, "verification.mismatch", {"reason": error_class})
            self._save(conn, doc)
        return state

    @staticmethod
    def settled_outcome(state: str, error_class: str | None) -> tuple[str, str | None] | None:
        """The (status, error code) `_settle` gives an intent for a worker-settled operation; None if unsettled."""
        if state == "verified":
            return "succeeded", None
        if state == "failed":
            return "failed", error_class if error_class in ACCESS_CODES else "provider_conflict"
        if state == "aborted" and error_class in PREFLIGHT_DENIALS:
            return "denied", error_class
        if state == "aborted":
            return "failed", "connector_unavailable" if error_class == "connector_unavailable" else "provider_unreachable"
        return None

    def _fail(self, conn, doc, code, message):
        doc.update(status="failed", error={"code": code, "message": message})
        self._event(conn, doc, "operation.failed", {"code": code})
        self._save(conn, doc)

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
            raise connector_error(exc, "The company's commerce connector is unavailable; nothing was planned") from exc

    def _replay(self, conn, actor: Principal, idempotency_key: str, request_hash: str, evidence) -> dict | None:
        existing = conn.intent_by_key(actor.tenant_id, actor.principal_id, idempotency_key)
        if not existing:
            return None
        # A replay is a protected read, not an authorization shortcut.
        existing_doc = self._load(conn, actor, existing["id"])
        if existing["request_hash"] != request_hash:
            raise api_error(409, "idempotency_conflict", "This key was already used for a different request")
        if self._protects_order(actor, existing_doc) and not owned(self._ctx(existing_doc), evidence):
            raise api_error(404, "not_found", "Intent not found")
        return self._output(conn, existing_doc)

    def _replayed_intent(self, actor: Principal, idempotency_key: str, request_hash: str) -> dict | None:
        """The stored intent for an already-used key, re-authorized before it is returned."""
        with self.store.tx() as conn:
            existing = conn.intent_by_key(actor.tenant_id, actor.principal_id, idempotency_key)
            if not existing:
                return None
            # A replay is a protected read, not an authorization shortcut.
            doc = self._load(conn, actor, existing["id"])
            if existing["request_hash"] != request_hash:
                raise api_error(409, "idempotency_conflict", "This key was already used for a different request")
        self._check_order_access(actor, doc)
        with self.store.tx() as conn:
            return self._output(conn, doc)

    def _cache_key(self, doc, policy) -> str:
        # A result read from one connector must never be served after the capability is rebound.
        tenant = self._connectors(doc["tenant_id"])
        reader = tenant.descriptors[tenant.binding(doc["capability"], "read")]
        return digest({"tenant": doc["tenant_id"], "customer": doc["customer_id"], "capability": doc["capability"],
                       "input": doc["input"], "policy_version": policy["version"],
                       "read_connector": reader.id, "read_fingerprint": reader.fingerprint})

    def _cached_read(self, conn, doc, policy) -> dict | None:
        return conn.cached_read(doc["tenant_id"], self._cache_key(doc, policy), time.time())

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
    def _delegation_valid(doc) -> bool:
        return any(p.tenant_id == doc["tenant_id"] and p.principal_id == doc["principal_id"]
                   and p.customer_id == doc["customer_id"] and p.role == "agent"
                   and doc["capability"] in p.scopes for p in DEMO_PRINCIPALS.values())

    def _check_return(self, conn, doc, policy, evidence) -> tuple[str, str] | None:
        violation = self._eligibility(doc, policy, evidence)
        if violation:
            return violation
        if conn.unresolved_operation(doc["tenant_id"], doc["input"]["order_id"]):
            return UNRESOLVED
        if evidence.return_exists:
            return ("return_already_exists", "A return already exists for this order")
        return None

    def _eligibility(self, doc, policy, evidence) -> tuple[str, str] | None:
        if not self._delegation_valid(doc):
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
        return None

    def create(self, actor: Principal, req: IntentRequest, idempotency_key: str,
               enabled_capabilities: frozenset[str] | None = None, *, plan_only: bool = False) -> dict:
        """Accept an intent: read, deny, ask for input, plan, or plan and execute.

        ``plan_only`` (a preview) never prepares or sends a write, whatever the policy says when the
        plan is stored: a write plan always waits in ``pending_approval`` for an explicit approval of
        its exact hash. A replay returns the stored intent and never executes either.
        """
        started_at = utcnow()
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
            replayed = conn.intent_by_key(actor.tenant_id, actor.principal_id, idempotency_key) is not None
            if not replayed and enabled_capabilities is not None and req.capability not in enabled_capabilities:
                raise api_error(403, "capability_not_enabled", "This capability is not enabled for the company")
            if not replayed and req.capability in WRITE_CAPABILITIES:
                self._require_writes(conn, actor.tenant_id)
            policy = conn.policy(actor.tenant_id)
        if replayed:
            replay = self._replayed_intent(actor, idempotency_key, request_hash)
            if replay is not None:
                return replay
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
            replay = self._replay(conn, actor, idempotency_key, request_hash, facts.get("evidence"))
            if replay is not None:
                return replay
            # The policy may have changed while the company was read; plan against the current one.
            policy = conn.policy(actor.tenant_id)
            now = utcnow()
            doc = {"id": "int_" + uuid4().hex, "tenant_id": actor.tenant_id, "principal_id": actor.principal_id,
                   "customer_id": actor.customer_id, "grant_id": actor.grant_id,
                   "capability": req.capability, "status": "needs_input",
                   "input": validated_input, "constraints": req.constraints.model_dump(), "note": req.note,
                   "created_at": now, "updated_at": now, "plan": None, "policy_version": policy["version"],
                   "approval": None, "result": None, "receipt": None, "error": None}
            conn.insert_intent(doc, idempotency_key, request_hash)
            # started_at precedes the company reads above, so time to outcome includes provider latency.
            self._event(conn, doc, "intent.received", {"capability": req.capability, "started_at": started_at})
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
            if plan_only or policy["require_return_approval"]:
                doc["status"] = "pending_approval"
                doc["approval"] = {"id": "apr_" + uuid4().hex, "status": "pending", "plan_hash": plan_hash,
                                   "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=self.settings.approval_ttl_seconds)).isoformat()}
                self._event(conn, doc, "approval.required",
                            {"plan_hash": plan_hash, **({"plan_only": True} if plan_only else {})})
                self._save(conn, doc)
            else:
                operation = self._prepare_operation(conn, doc)
            response = self._output(conn, doc)
        if operation and not self.store.queues_dispatch:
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
            conn.cache_read(doc["tenant_id"], self._cache_key(doc, policy), result,
                            time.time() + self.settings.cache_ttl_seconds)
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
                     "grant_id": doc.get("grant_id"),
                     "order_id": doc["input"]["order_id"], "reason": doc["input"]["reason"],
                     "fee_cents": doc["plan"]["fee_cents"], "currency": doc["plan"]["currency"],
                     "connector_pin": self._connectors(doc["tenant_id"]).pin(doc["capability"])}
        operation["idempotency_key"] = operation["id"]
        now = utcnow()
        conn.insert_operation(operation, doc["id"], now)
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
            # Locked for update, so an approval and a withdrawal cannot both win.
            doc = self._load(conn, actor, intent_id, lock="update")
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
            policy = conn.policy(actor.tenant_id)
            if policy["version"] != doc["policy_version"]:
                approval["status"] = "stale"
                self._deny(conn, doc, "policy_changed", "Policy changed; submit a new request to review the current plan")
                return self._output(conn, doc)
            violation = self._check_return(conn, doc, policy, evidence)
            if violation:
                approval["status"] = "invalidated"
                self._deny(conn, doc, *violation)
                return self._output(conn, doc)
            self._require_writes(conn, actor.tenant_id)
            approval["status"] = "approved"
            self._event(conn, doc, "approval.granted", {"operator_id": actor.principal_id, "plan_hash": req.plan_hash})
            operation = self._prepare_operation(conn, doc)
            if self.store.queues_dispatch:
                return self._output(conn, doc)
        return self._execute(actor, intent_id, operation)

    def withdraw(self, actor: Principal, intent_id: str) -> dict:
        """The intent's own agent withdraws a write that still awaits approval; it is never executed."""
        if actor.role != "agent":
            raise api_error(403, "agent_required", "Only the requesting agent can withdraw its request")
        with self.store.tx() as conn:
            # Locked like an approval, so a withdrawal and an operator decision cannot both win.
            doc = self._load(conn, actor, intent_id, lock="update")
            approval = doc.get("approval")
            if approval and approval["status"] == "withdrawn":
                return self._output(conn, doc)
            if doc["status"] != "pending_approval" or not approval or approval["status"] != "pending":
                raise api_error(409, "not_withdrawable", "Only a plan that still awaits approval can be withdrawn")
            approval["status"] = "withdrawn"
            self._event(conn, doc, "approval.withdrawn", {"principal_id": actor.principal_id,
                                                          "plan_hash": approval["plan_hash"]})
            self._deny(conn, doc, "customer_withdrew", "The customer withdrew this request before approval")
            return self._output(conn, doc)

    def _execute(self, actor, intent_id, operation):
        with self.store.tx() as conn:
            # Another writer may have prepared an operation on this order since the plan was checked.
            if conn.unresolved_operation(operation["tenant_id"], operation["order_id"],
                                         prepared_before=operation["id"]):
                conn.set_operation_state(operation["tenant_id"], operation["id"], "aborted")
                doc = self._load(conn, actor, intent_id)
                self._deny(conn, doc, *UNRESOLVED)
                return self._output(conn, doc)
            writes_enabled = self._write_controls(conn, operation["tenant_id"])["writes_enabled"]
        if not writes_enabled:
            # Switched off between approval and this call: nothing has been sent yet.
            return self._operation_failed(actor, intent_id, operation, "writes_disabled", WRITES_DISABLED,
                                          state="aborted")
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
        except KnownRejection as exc:
            if exc.code in ACCESS_CODES:
                # Refused before processing (credential, scope, throttling): fail it, never resend it.
                wait = {"retry_after_seconds": exc.retry_after_seconds} if exc.retry_after_seconds is not None else {}
                return self._operation_failed(actor, intent_id, operation, exc.code,
                                              ACCESS_FAILURES[exc.code] + WRITE_NOT_SENT_AGAIN, state="failed",
                                              details=wait)
            return self._operation_failed(actor, intent_id, operation, "provider_conflict", PROVIDER_CONFLICT,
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
            conn.set_operation_state(operation["tenant_id"], operation["id"], "unknown")
            self._event(conn, doc, "verification.required", {"operation_id": operation["id"], "reason": reason})
            self._save(conn, doc)
            return self._output(conn, doc)

    def _operation_failed(self, actor, intent_id, operation, code, message, *, state, details=None):
        with self.store.tx() as conn:
            doc = self._load(conn, actor, intent_id)
            doc.update(status="failed", error={"code": code, "message": message})
            conn.set_operation_state(operation["tenant_id"], operation["id"], state)
            self._event(conn, doc, "operation.failed", {"code": code, **(details or {})})
            self._save(conn, doc)
            return self._output(conn, doc)

    def reconcile(self, actor: Principal, intent_id: str, automatic: bool = False) -> dict:
        with self.store.tx() as conn:
            self._settle(conn, self._load(conn, actor, intent_id))
        with self.store.tx() as conn:
            doc = self._load(conn, actor, intent_id)
            if doc["status"] == "succeeded":
                return self._output(conn, doc)
            if doc["status"] != "verification_pending":
                raise api_error(409, "not_reconcilable", "Only ambiguous operations can be reconciled")
            operation = conn.intent_operation(actor.tenant_id, intent_id)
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
            conn.set_operation_state(operation["tenant_id"], operation["id"], "verified", provider_ref=result["return_id"])
            conn.invalidate_cache(actor.tenant_id)
            self._event(conn, doc, "operation.verified", {"operation_id": operation["id"], "return_id": result["return_id"], "automatic": automatic})
            self._event(conn, doc, "intent.succeeded", {"verification": "verified"})
            self._save(conn, doc)
            return self._output(conn, doc)

    def facts(self, operation, now: datetime, read_provider: bool = True) -> DispatchFacts:
        """The durable worker's AuthoritySource: the intent's delegation, approval and policy as they are now."""
        # Called as the transition guard: these reads join the transition's transaction and hold the
        # intent and policy FOR SHARE beside the grant, so an approval or policy change waits for the write.
        with self.store.tx() as conn:
            doc = conn.intent(operation.tenant_id, operation.intent_id, lock=True)["document"]
            policy = conn.policy(operation.tenant_id, lock=True)
            registered = conn.versions_registered(operation.workflow_version, operation.connector_version)
            writes_enabled = self._write_controls(conn, operation.tenant_id, lock=True)["writes_enabled"]
        approval, delegated = doc["approval"], self._delegation_valid(doc)
        eligibility = self._dispatch_eligibility(doc, policy, read_provider)
        # The evidence read takes time: judge the approval at its end, and never let a write go out
        # under a lease that expired meanwhile, since another worker may already be verifying the row.
        now = max(now, datetime.now(timezone.utc))
        if ((eligibility is None or eligibility in HOLD) and operation.lease_expires_at is not None
                and now >= operation.lease_expires_at):
            eligibility = "connector_unavailable"
        return DispatchFacts(
            now=now, grant_active=delegated, grant_scopes=frozenset({doc["capability"]} if delegated else ()),
            capability=doc["capability"], writes_enabled=writes_enabled, approval_required=approval is not None,
            approval_status=approval and approval["status"], approved_plan_hash=approval and approval["plan_hash"],
            current_plan_hash=self._plan_hash(doc),
            approval_expires_at=datetime.fromisoformat(approval["expires_at"]) if approval else None,
            pinned_policy_version=doc["policy_version"], current_policy_version=policy["version"],
            eligibility_violation=eligibility, fee_cents=doc["plan"]["fee_cents"],
            max_fee_cents=doc["constraints"]["max_fee_cents"],
            pinned_versions=(operation.workflow_version, operation.connector_version),
            supported_versions=frozenset({(WORKFLOW_VERSION, operation.connector_version)} if registered else ()))

    def _dispatch_eligibility(self, doc, policy, read_provider: bool = True) -> str | None:
        """Re-read the company's evidence for the order: it may have changed since approval."""
        enabled = self.enabled_capabilities(doc["tenant_id"]) if self.enabled_capabilities else None
        if enabled is not None and doc["capability"] not in enabled:
            # Disabled or uncredentialed connectors hold the operation; nothing is sent until they are back.
            return "connector_unavailable"
        if not read_provider:
            return None
        try:
            evidence = self._facts(doc, read=False)["evidence"]
        except HTTPException:
            return "connector_unavailable"
        violation = self._eligibility(doc, policy, evidence)
        if violation:
            return violation[0]
        return "return_already_exists" if evidence.return_exists else None

    def analytics(self, actor: Principal, days: int) -> dict:
        now = datetime.now(timezone.utc)
        with self.store.tx() as conn:
            rows = conn.analytics_rows(actor.tenant_id, (now - timedelta(days=days)).isoformat(), MAX_INTENTS)
        try:
            environment = self._connectors(actor.tenant_id).environment
        except ConnectorUnavailable:
            environment = "mock"
        return summarize(rows, days=days, environment=environment, now=now,
                         settle=self.settled_outcome if self.store.queues_dispatch else None)

    def metrics(self, actor: Principal) -> dict:
        with self.store.tx() as conn:
            m = conn.metrics(actor.tenant_id)
            counts, caps, events = m["by_status"], m["by_capability"], m["cache_events"]
            # From the operations ledger, so any connector counts: writes the company has confirmed to us,
            # and operations that may have reached it and are not resolved yet.
            states = m["operation_states"]
            return {"total_intents": sum(counts.values()), "successful_intents": counts.get("succeeded", 0),
                    "pending_approvals": counts.get("pending_approval", 0), "verification_pending": counts.get("verification_pending", 0),
                    "denied_intents": counts.get("denied", 0), "failed_intents": counts.get("failed", 0),
                    "cache_hits": events.get("cache.hit", 0), "cache_misses": events.get("cache.miss", 0),
                    "connector_writes": states.get("verified", 0),
                    "operations_unresolved": sum(n for state, n in states.items() if state not in TERMINAL),
                    "by_status": counts, "by_capability": caps}
