"""Typed commerce connector contract, version 1.

Every call receives a server-derived ``CommerceContext``; nothing in it comes from
intent text. Connector output is untrusted data: the gateway parses it with the
records below and re-checks that it belongs to the calling tenant and customer.
"""
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol, TypeVar, runtime_checkable

from .. import company
from pydantic import BaseModel, ConfigDict, Field, ValidationError

CONTRACT_VERSION = "1"


class Role(str, Enum):
    READ = "read"
    WRITE = "write"
    VERIFY = "verify"


CAPABILITY_ROLES = company.CAPABILITY_ROLES


@dataclass(frozen=True)
class CommerceContext:
    tenant_id: str
    customer_id: str | None


# Why a provider refused the connector itself rather than the business request. Each is stable,
# carries no credential material, and is the same on reads and writes; any other code is a
# business rejection. A connector reports one of these only from the provider's status, never
# from free-form provider text.
CREDENTIAL_REJECTED = "authorization_required"  # unknown, revoked or malformed credential
CREDENTIAL_EXPIRED = "reauthorization_required"  # a credential the provider says has expired
SCOPE_MISSING = "insufficient_scope"  # authenticated, but not permitted this call
PROVIDER_THROTTLED = "provider_throttled"  # rate limited; nothing was processed
ACCESS_CODES = frozenset({CREDENTIAL_REJECTED, CREDENTIAL_EXPIRED, SCOPE_MISSING, PROVIDER_THROTTLED})


class ConnectorError(Exception):
    code = "connector_error"
    # Seconds the provider asked the caller to wait, when it said so (HTTP Retry-After).
    retry_after_seconds: int | None = None

    def __init__(self, message: str = "", *, code: str | None = None, retry_after_seconds: int | None = None):
        super().__init__(message)
        if code:
            self.code = code
        if retry_after_seconds is not None:
            self.retry_after_seconds = retry_after_seconds


class KnownRejection(ConnectorError):
    """The provider definitively refused the request and committed nothing."""
    code = "provider_rejected"


class SafePreDispatchFailure(ConnectorError):
    """The request never reached the provider; the same operation key may be retried."""
    code = "provider_unreachable"


class AmbiguousOutcome(ConnectorError):
    """The provider may have committed. Reconcile by operation key before any further write.

    A timeout after a request was sent is always this, never a failure.
    """
    code = "provider_outcome_unknown"


class InvalidEvidence(ConnectorError):
    """Provider output is malformed or does not belong to the calling context."""
    code = "invalid_evidence"


class VerificationUnavailable(ConnectorError):
    """The authoritative lookup could not run. Distinct from an authoritative 'not found'."""
    code = "verification_unavailable"


class Record(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, frozen=True)


class Product(Record):
    id: str = Field(min_length=1)
    name: str
    description: str
    price_cents: int = Field(ge=0)
    currency: str
    inventory: int | None = Field(default=None, ge=0, description="None when the provider does not report stock")


class Order(Record):
    id: str = Field(min_length=1)
    customer_id: str = Field(min_length=1)
    status: str
    delivered_at: str | None
    total_cents: int = Field(ge=0)
    currency: str
    carrier: str
    tracking_number: str


class OrderEvidence(Record):
    """Ownership and eligibility facts. The gateway, not the provider, applies policy to them."""
    order_id: str = Field(min_length=1)
    customer_id: str = Field(min_length=1)
    status: str
    delivered_at: str | None
    return_exists: bool
    as_of: str
    source: str


class ReturnRecord(Record):
    return_id: str = Field(min_length=1)
    order_id: str
    customer_id: str
    status: str
    operation_key: str
    fee_cents: int
    currency: str
    created_at: str | None = None
    label: str | None = None


@dataclass(frozen=True)
class ProductQuery:
    query: str = ""
    max_price_cents: int | None = None


@dataclass(frozen=True)
class ReturnRequest:
    order_id: str
    reason: str
    fee_cents: int
    currency: str
    operation_key: str


@dataclass(frozen=True)
class Guarantees:
    """What a connector's provider guarantees; the dispatcher plans retries from these.

    ``absence_authoritative_after_seconds`` is how long after a write a 'not found'
    lookup proves the write did not commit; ``None`` means absence never proves it.
    """
    idempotent_by_key: bool = False
    lookup_by_key: bool = False
    absence_authoritative_after_seconds: float | None = None


@runtime_checkable
class CommerceReader(Protocol):
    def search_products(self, ctx: CommerceContext, query: ProductQuery) -> list[Product]: ...

    def get_order(self, ctx: CommerceContext, order_id: str) -> Order | None:
        """Return the order only if ``ctx.customer_id`` owns it; never reveal that it exists."""

    def order_evidence(self, ctx: CommerceContext, order_id: str) -> OrderEvidence | None: ...


@runtime_checkable
class ReturnWriter(Protocol):
    def create_return(self, ctx: CommerceContext, request: ReturnRequest) -> ReturnRecord: ...


@runtime_checkable
class ReturnVerifier(Protocol):
    def find_return(self, ctx: CommerceContext, operation_key: str) -> ReturnRecord | None:
        """Look up a return by operation key; ``None`` is read as absence per ``Guarantees``.

        Callers, including operator and worker reconciliation, must pass the operation's own
        customer in ``ctx``. Without one a verifier raises ``VerificationUnavailable`` rather
        than returning ``None``, which could be mistaken for authoritative non-commit.
        """


ROLE_PROTOCOLS = {"read": CommerceReader, "write": ReturnWriter, "verify": ReturnVerifier}

R = TypeVar("R", bound=Record)


def parse(model: type[R], value: Any) -> R:
    if isinstance(value, model):
        return value
    try:
        return model.model_validate(value)
    except ValidationError as exc:
        raise InvalidEvidence(f"Provider returned an invalid {model.__name__}") from exc


def owned(ctx: CommerceContext, record: Order | OrderEvidence | None) -> bool:
    """Re-check customer ownership; a connector that leaks another customer's record fails closed."""
    return record is not None and ctx.customer_id is not None and record.customer_id == ctx.customer_id


def verify_return(ctx: CommerceContext, request: ReturnRequest, value: Any) -> ReturnRecord:
    """Return the record only if it proves exactly the requested return was created."""
    record = parse(ReturnRecord, value)
    expected = (request.order_id, ctx.customer_id, request.operation_key, request.fee_cents,
                request.currency, "created")
    actual = (record.order_id, record.customer_id, record.operation_key, record.fee_cents,
              record.currency, record.status)
    if actual != expected:
        raise InvalidEvidence("Provider return does not match the approved operation")
    return record
