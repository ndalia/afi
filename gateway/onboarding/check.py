"""Run an operator-confirmed proposal through the gateway's own read and verification code.

The profile is bound by ``TenantConnectors.from_profile`` (the registry the engine uses),
orders are read through ``reader("orders.track")`` and returns are looked up through
``pinned_verifier``, the reconciliation path that uses the connector recorded on an
operation. ``create_return`` is never called, and a write binding is shown to be refused.
"""
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
import os
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import ValidationError

from ..commerce import ConnectorConfigError, http_factory
from ..commerce.contract import CONTRACT_VERSION, CommerceContext, ConnectorError, VerificationUnavailable
from ..commerce.http_connector import LOOPBACK_HOSTS
from ..commerce.registry import ConnectorUnavailable, TenantConnectors
from ..company import CompanyProfile


class CheckRefused(ValueError):
    """The confirmed profile is outside what this prototype may run."""


@dataclass
class Step:
    title: str
    status: str  # pass | fail | skip | info
    detail: str
    evidence: Any = None


@dataclass
class CheckInput:
    profile: dict
    customer_id: str = "cus_alice"
    other_customer_id: str = "cus_bob"
    order_id: str = "ord_1001"
    operation_key: str | None = None
    confirm_bindings: bool = False
    confirm_lookup_by_operation: bool = False


@dataclass
class CheckResult:
    tenant_id: str
    steps: list[Step] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(s.status != "fail" for s in self.steps)

    def as_dict(self) -> dict:
        return {"tenant_id": self.tenant_id, "ok": self.ok, "steps": [asdict(s) for s in self.steps]}


def confirmed_profile(request: CheckInput) -> CompanyProfile:
    """Apply the operator's confirmations; refuse anything that would enable a write."""
    if not request.confirm_bindings:
        raise CheckRefused("The operator has not confirmed the proposed bindings")
    try:
        profile = CompanyProfile.model_validate(request.profile)
    except ValidationError as exc:
        raise CheckRefused(f"Invalid company profile: {exc.errors(include_url=False, include_input=False)}") from exc
    if "returns.create" in profile.capabilities or any("write" in c.roles for c in profile.connectors):
        raise CheckRefused("Spec-derived profiles never enable writes; remove returns.create and the write role")
    for connector in profile.connectors:
        if connector.kind != "http":
            raise CheckRefused(f"{connector.id}: this prototype only runs http connectors")
        if connector.settings.get("idempotent_writes") is not False:
            raise CheckRefused(f"{connector.id}: idempotent_writes must stay false until the write-enablement gate")
        host = urlsplit(str(connector.settings.get("base_url", ""))).hostname
        if host not in LOOPBACK_HOSTS:
            raise CheckRefused(f"{connector.id}: this prototype only calls local services (got host {host!r})")
    data = profile.model_dump(mode="json")
    for connector in data["connectors"]:
        if "verify" in connector["roles"]:
            connector["settings"]["lookup_by_operation"] = request.confirm_lookup_by_operation
    return CompanyProfile.model_validate(data)


def _record(value) -> Any:
    return value.model_dump(mode="json") if hasattr(value, "model_dump") else value


def run_check(request: CheckInput, *, credentials: Callable[[str], str | None] = os.environ.get) -> CheckResult:
    profile = confirmed_profile(request)
    result = CheckResult(profile.tenant_id)
    steps = result.steps
    opened: list[Any] = []
    try:
        try:
            tenant = TenantConnectors.from_profile(profile, {"http": http_factory}, credentials=credentials)
        except ConnectorConfigError as exc:
            steps.append(Step("Registry binds the confirmed profile", "fail", str(exc)))
            return result
        bound = sorted(c for c in profile.capabilities if tenant.available(c))
        steps.append(Step("Registry binds the confirmed profile",
                          "pass" if tenant.status and all(s == "configured" for s in tenant.status.values()) else "fail",
                          f"Connector status {tenant.status}; serving {bound or 'no capabilities'}",
                          {"status": tenant.status, "capabilities": bound}))
        alice = CommerceContext(profile.tenant_id, request.customer_id)
        bob = CommerceContext(profile.tenant_id, request.other_customer_id)
        _read_steps(tenant, alice, bob, request.order_id, steps, opened)
        _verify_steps(tenant, profile, alice, request, steps, opened)
        _write_refusal_step(profile, steps, credentials)
        return result
    finally:
        for instance in opened:
            getattr(instance, "close", lambda: None)()


def _read_steps(tenant, alice, bob, order_id, steps, opened):
    title = f"orders.track read path: {alice.customer_id} looks up {order_id}"
    try:
        reader = tenant.reader("orders.track")
    except ConnectorUnavailable as exc:
        steps.append(Step(title, "skip", str(exc)))
        return
    opened.append(reader)
    try:
        order = reader.get_order(alice, order_id)
        evidence = reader.order_evidence(alice, order_id)
    except ConnectorError as exc:
        steps.append(Step(title, "fail", f"{type(exc).__name__} ({exc.code}): {exc}"))
        return
    steps.append(Step(title, "pass" if order is not None else "fail",
                      f"status {order.status}, carrier {order.carrier}" if order else "No order returned",
                      {"order": _record(order), "evidence": _record(evidence)}))
    try:
        foreign = reader.get_order(bob, order_id)
        missing = reader.get_order(alice, f"ord_missing_{uuid4().hex[:8]}")
    except ConnectorError as exc:
        steps.append(Step("Ownership", "fail", f"{type(exc).__name__} ({exc.code}): {exc}"))
        return
    steps.append(Step(f"Ownership: {bob.customer_id} gets the same answer as a missing order",
                      "pass" if foreign is None and missing is None else "fail",
                      "Both are 'not found'; the order's existence is not revealed"
                      if foreign is None and missing is None else "Another customer's order was returned",
                      {"other_customer": _record(foreign), "missing_order": _record(missing)}))


def _verify_steps(tenant, profile, alice, request, steps, opened):
    title = "Verification: look up a return by operation key through the pinned verifier"
    verifier_id = profile.bindings.verify
    if verifier_id is None:
        steps.append(Step(title, "skip", "No verify binding was proposed: the spec has no return lookup by key"))
        return
    descriptor = tenant.descriptors.get(verifier_id)
    if descriptor is None or not descriptor.guarantees.lookup_by_key:
        steps.append(Step(title, "skip", "The operator has not confirmed lookup_by_operation, so the verifier is not used"))
        return
    # The same identity an operation records when it is prepared (TenantConnectors.pin).
    pin = {"verify": verifier_id, "contract_version": CONTRACT_VERSION, "verify_fingerprint": descriptor.fingerprint}
    verifier = tenant.pinned_verifier(pin)
    opened.append(verifier)
    if request.operation_key:
        try:
            record = verifier.find_return(alice, request.operation_key)
            steps.append(Step(f"{title}: {request.operation_key}",
                              "pass" if record is not None else "fail",
                              f"Found {record.return_id} ({record.status}) for {record.order_id}" if record
                              else "No return found for this key", _record(record)))
        except ConnectorError as exc:
            steps.append(Step(title, "fail", f"{type(exc).__name__} ({exc.code}): {exc}"))
    unknown = f"op_unknown_{uuid4().hex[:8]}"
    try:
        absent = verifier.find_return(alice, unknown)
        absence = descriptor.guarantees.absence_authoritative_after_seconds
        steps.append(Step(f"Absence is not proof: unknown key {unknown}", "pass" if absent is None else "fail",
                          "Not found. absence_authoritative_after_seconds is unset, so an ambiguous write with this "
                          "key would stay unresolved for manual review, never be retried blindly"
                          if absence is None else f"Not found; authoritative only {absence}s after the write",
                          {"record": _record(absent), "absence_authoritative_after_seconds": absence}))
    except ConnectorError as exc:
        steps.append(Step("Absence is not proof", "fail", f"{type(exc).__name__} ({exc.code}): {exc}"))
    try:
        verifier.find_return(CommerceContext(alice.tenant_id, None), unknown)
        steps.append(Step("Verifier refuses a lookup without the operation's customer", "fail",
                          "A lookup without a customer returned an answer"))
    except VerificationUnavailable as exc:
        steps.append(Step("Verifier refuses a lookup without the operation's customer", "pass",
                          f"VerificationUnavailable: {exc}"))


def _write_refusal_step(profile: CompanyProfile, steps, credentials):
    """Show that binding returns.create to the proposed connector, as proposed, is refused at startup."""
    title = "Write stays disabled: binding returns.create as proposed is refused"
    data = profile.model_dump(mode="json")
    connector = data["connectors"][0]
    connector["roles"] = sorted({*connector["roles"], "read", "write", "verify"})
    data["capabilities"] = [*data["capabilities"], "returns.create"]
    data["bindings"] = {"read": connector["id"], "write": connector["id"], "verify": connector["id"]}
    try:
        TenantConnectors.from_profile(data, {"http": http_factory}, credentials=credentials)
    except ConnectorConfigError as exc:
        steps.append(Step(title, "pass", f"Registry: {exc}"))
        return
    steps.append(Step(title, "fail", "The registry accepted a write binding without confirmed guarantees"))


def check_input(body: Mapping[str, Any]) -> CheckInput:
    known = CheckInput.__dataclass_fields__
    return CheckInput(**{k: v for k, v in body.items() if k in known})
