"""The worker's single adapter over the commerce connector contract.

Connectors implement 01's ReturnWriter / ReturnVerifier; this maps their typed errors
to `Outcome` and resolves them only through the pin stored on the operation, so a
repointed or removed connector is never silently replaced mid-mutation.
"""
from typing import Any

from gateway.commerce.contract import (ACCESS_CODES, AmbiguousOutcome, CommerceContext, ConnectorError, Guarantees, InvalidEvidence,
                                       KnownRejection, ReturnRequest, SafePreDispatchFailure, verify_return)
from gateway.commerce.registry import ConnectorRegistry, ConnectorUnavailable
from gateway.workflows.retry import Outcome

from .ports import DispatchResult, LookupResult, Operation

PIN = "connector_pin"


def context(operation: Operation) -> CommerceContext:
    """The operation's own tenant and customer, never an operator's or the caller's."""
    return CommerceContext(operation.tenant_id, operation.request.get("customer_id"))


def return_request(operation: Operation) -> ReturnRequest:
    request = operation.request
    return ReturnRequest(order_id=request["order_id"], reason=request["reason"], fee_cents=request["fee_cents"],
                         currency=request["currency"], operation_key=operation.operation_key)


class ReturnConnector:
    def __init__(self, connector: Any, guarantees: Guarantees):
        self.connector, self.guarantees = connector, guarantees

    def dispatch(self, operation: Operation) -> DispatchResult:
        ctx, request = context(operation), return_request(operation)
        try:
            record = verify_return(ctx, request, self.connector.create_return(ctx, request))
        except KnownRejection as exc:
            return DispatchResult(Outcome.KNOWN_REJECTION, error_class=exc.code if exc.code in ACCESS_CODES else None)
        except SafePreDispatchFailure as exc:
            return DispatchResult(Outcome.SAFE_PRE_DISPATCH_FAILURE,
                                  retry_after_seconds=getattr(exc, "retry_after_seconds", None))
        except InvalidEvidence:
            return DispatchResult(Outcome.INVALID_EVIDENCE)
        except (AmbiguousOutcome, ConnectorError):
            return DispatchResult(Outcome.AMBIGUOUS_OUTCOME)
        return DispatchResult(Outcome.ACCEPTED, provider_ref=record.return_id)

    def lookup(self, operation: Operation) -> LookupResult:
        ctx, request = context(operation), return_request(operation)
        try:
            found = self.connector.find_return(ctx, operation.operation_key)
            if found is None:
                return LookupResult(Outcome.ABSENT)
            record = verify_return(ctx, request, found)
        except InvalidEvidence:
            return LookupResult(Outcome.INVALID_EVIDENCE)
        except ConnectorError:
            # Only an authoritative "not found" is absence; any other lookup error proves nothing.
            return LookupResult(Outcome.VERIFICATION_UNAVAILABLE)
        return LookupResult(Outcome.VERIFIED, provider_ref=record.return_id)


class CommerceConnectors:
    """ConnectorSource over the registry: an operation's pinned connectors, or None if they are gone."""

    def __init__(self, registry: ConnectorRegistry):
        self.registry = registry

    def writer(self, operation: Operation) -> ReturnConnector | None:
        return self._pinned(operation, "write", operation.write_connector_id)

    def verifier(self, operation: Operation) -> ReturnConnector | None:
        return self._pinned(operation, "verify", operation.verify_connector_id)

    def _pinned(self, operation: Operation, role: str, connector_id: str) -> ReturnConnector | None:
        pin = operation.request.get(PIN) or {}
        if pin.get(role) != connector_id:
            return None
        try:
            tenant = self.registry.tenant(operation.tenant_id)
            connector = tenant.pinned_writer(pin) if role == "write" else tenant.pinned_verifier(pin)
        except ConnectorUnavailable:
            return None
        return ReturnConnector(connector, tenant.descriptors[connector_id].guarantees)
