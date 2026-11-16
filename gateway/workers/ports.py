"""Interfaces between the worker and its durable store, connectors, and authority source."""
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol

from gateway.workflows.lifecycle import Event, State
from gateway.workflows.preflight import DispatchFacts
from gateway.commerce.contract import Guarantees
from gateway.persistence.errors import PreconditionFailed
from gateway.workflows.retry import Outcome

ClaimKind = Literal["dispatch", "verify"]


@dataclass(frozen=True)
class Operation:
    id: str
    tenant_id: str
    intent_id: str
    operation_key: str
    write_connector_id: str
    verify_connector_id: str
    workflow_version: str
    connector_version: str
    request: dict[str, Any] = field(default_factory=dict)
    state: State = State.PREPARED
    attempt_count: int = 0
    verify_attempts: int = 0
    next_attempt_at: datetime | None = None
    lease_owner: str | None = None
    lease_token: int = 0
    lease_expires_at: datetime | None = None
    first_dispatched_at: datetime | None = None
    escalated_at: datetime | None = None
    last_error_class: str | None = None
    provider_ref: str | None = None


@dataclass(frozen=True)
class Lease:
    operation_id: str
    tenant_id: str
    owner: str
    token: int
    expires_at: datetime


class IdempotencyConflict(ValueError):
    """The operation key is already bound to a different request."""


class StaleLease(RuntimeError):
    """The lease expired or another worker re-claimed the operation; the write was refused."""


class OperationStore(Protocol):
    def enqueue(self, operation: Operation, now: datetime) -> Operation:
        """Insert once per (tenant_id, operation_key); a duplicate returns the existing row.

        Raises IdempotencyConflict when the key is reused with a different request.
        """

    def get(self, tenant_id: str, operation_id: str) -> Operation | None: ...

    def claim(self, kind: ClaimKind, now: datetime, lease_seconds: float, owner: str) -> tuple[Operation, Lease] | None:
        """Lease one due operation (`SKIP LOCKED` in PostgreSQL) and bump its fencing token.

        dispatch: prepared, due, no live lease.
        verify: awaiting_verification or unknown and due with no live lease, or dispatching with an expired lease.
        """

    def claim_for_reconciliation(self, tenant_id: str, operation_id: str, now: datetime, lease_seconds: float,
                                 owner: str) -> tuple[Operation, Lease] | None:
        """Lease one possibly committed operation on operator request, including escalated ones."""

    def transition(self, lease: Lease, expected: State, event: Event, now: datetime, *, release: bool = False,
                   guard: Callable[[Operation], list[str]] | None = None, **fields: Any) -> Operation:
        """Compare-and-set `expected` -> advance(expected, event) under a live, current lease.

        `guard` runs in the same lock or transaction as the write (PostgreSQL: grant row `FOR SHARE`).
        A non-empty result raises PreconditionFailed and writes nothing.
        """

    def schedule(self, lease: Lease, next_attempt_at: datetime | None, now: datetime, **fields: Any) -> Operation:
        """Release the lease and record when the operation is next due (None: only on operator request)."""

    def history(self, tenant_id: str, operation_id: str) -> list[tuple[str, str, str, datetime]]:
        """(from_state, event, to_state, at) for every applied transition."""


@dataclass(frozen=True)
class DispatchResult:
    outcome: Outcome
    provider_ref: str | None = None
    retry_after_seconds: float | None = None
    # For a known rejection: the connector's access code (gateway.commerce.contract.ACCESS_CODES), if any.
    error_class: str | None = None


@dataclass(frozen=True)
class LookupResult:
    outcome: Outcome
    provider_ref: str | None = None


class OperationConnector(Protocol):
    """The worker's internal port. Only gateway.workers.commerce implements it over real connectors."""

    guarantees: Guarantees

    def dispatch(self, operation: Operation) -> DispatchResult:
        """Send the write under `operation.operation_key`. Raising anything means the outcome is unknown."""

    def lookup(self, operation: Operation) -> LookupResult:
        """Read the provider's record for `operation.operation_key` and check it against the request."""


class ConnectorSource(Protocol):
    def writer(self, operation: Operation) -> OperationConnector | None:
        """The write connector pinned on the operation, or None when it is no longer available."""

    def verifier(self, operation: Operation) -> OperationConnector | None:
        """The verify connector pinned on the operation, never the tenant's current binding."""


class ConnectorsById(dict):
    """A fixed ConnectorSource keyed by the pinned connector ids."""

    def writer(self, operation: Operation) -> OperationConnector | None:
        return self.get(operation.write_connector_id)

    def verifier(self, operation: Operation) -> OperationConnector | None:
        return self.get(operation.verify_connector_id)


class WriteBudget(Protocol):
    def take(self, tenant_id: str, connector_id: str) -> float | None:
        """Spend one provider write, or return the seconds to wait when none is left. Must not block."""

    def wait(self, tenant_id: str, connector_id: str) -> float | None:
        """The seconds to wait when no write is left, spending nothing. Must not block."""


class AuthoritySource(Protocol):
    def facts(self, operation: Operation, now: datetime, read_provider: bool = True) -> DispatchFacts:
        """Current grant, approval, policy, eligibility, constraint, and version facts for preflight.

        With `read_provider=False` the provider's eligibility evidence is not read, so the row must not be sent.
        """
