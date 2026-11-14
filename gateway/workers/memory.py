"""Thread-safe in-memory OperationStore: the reference behaviour for durable stores.

It holds no data across processes, so it demonstrates the contract rather than
durability. The PostgreSQL store must pass the same contract tests.
"""
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
import threading
from typing import Any

from gateway.workflows.lifecycle import RECONCILABLE, TERMINAL, Event, State, advance

from .ports import ClaimKind, IdempotencyConflict, Lease, Operation, PreconditionFailed, StaleLease


class InMemoryOperationStore:
    def __init__(self):
        self._lock = threading.Lock()
        self._rows: dict[str, Operation] = {}
        self._keys: dict[tuple[str, str], str] = {}
        self._history: dict[str, list[tuple[str, str, str, datetime]]] = {}

    def enqueue(self, operation: Operation, now: datetime) -> Operation:
        with self._lock:
            existing = self._keys.get((operation.tenant_id, operation.operation_key))
            if existing:
                row = self._rows[existing]
                if row.request != operation.request:
                    raise IdempotencyConflict(f"{operation.operation_key} is bound to a different request")
                return row
            row = replace(operation, state=State.PREPARED, next_attempt_at=operation.next_attempt_at or now)
            self._rows[row.id] = row
            self._keys[(row.tenant_id, row.operation_key)] = row.id
            self._history[row.id] = []
            return row

    def get(self, tenant_id: str, operation_id: str) -> Operation | None:
        with self._lock:
            row = self._rows.get(operation_id)
            return row if row and row.tenant_id == tenant_id else None

    def claim(self, kind: ClaimKind, now: datetime, lease_seconds: float, owner: str):
        with self._lock:
            due = sorted((row for row in self._rows.values() if self._claimable(row, kind, now)),
                         key=lambda row: (row.next_attempt_at or now, row.id))
            return self._lease(due[0], now, lease_seconds, owner) if due else None

    def claim_for_reconciliation(self, tenant_id: str, operation_id: str, now: datetime, lease_seconds: float,
                                 owner: str):
        with self._lock:
            row = self._rows.get(operation_id)
            if not row or row.tenant_id != tenant_id or self._leased(row, now):
                return None
            if row.state not in RECONCILABLE and row.state is not State.DISPATCHING:
                return None
            return self._lease(row, now, lease_seconds, owner)

    def transition(self, lease: Lease, expected: State, event: Event, now: datetime, *, release: bool = False,
                   guard: Callable[[Operation], list[str]] | None = None, **fields: Any) -> Operation:
        with self._lock:
            row = self._current(lease, now)
            if row.state is not State(expected):
                raise StaleLease(f"{row.id} is {row.state.value}, expected {State(expected).value}")
            target = advance(row.state, event)
            if guard and (reasons := guard(row)):
                raise PreconditionFailed(reasons)
            if release or target in TERMINAL:
                fields.update(lease_owner=None, lease_expires_at=None)
            if target is State.ESCALATED:
                fields.update(escalated_at=now, next_attempt_at=None)
            updated = replace(row, state=target, **fields)
            self._rows[row.id] = updated
            self._history[row.id].append((row.state.value, Event(event).value, target.value, now))
            return updated

    def schedule(self, lease: Lease, next_attempt_at: datetime | None, now: datetime, **fields: Any) -> Operation:
        with self._lock:
            row = self._current(lease, now)
            updated = replace(row, next_attempt_at=next_attempt_at, lease_owner=None, lease_expires_at=None, **fields)
            self._rows[row.id] = updated
            return updated

    def history(self, tenant_id: str, operation_id: str):
        with self._lock:
            row = self._rows.get(operation_id)
            return list(self._history[operation_id]) if row and row.tenant_id == tenant_id else []

    @staticmethod
    def _leased(row: Operation, now: datetime) -> bool:
        return row.lease_expires_at is not None and row.lease_expires_at > now

    def _claimable(self, row: Operation, kind: ClaimKind, now: datetime) -> bool:
        if kind == "verify" and row.state is State.DISPATCHING:
            return row.lease_expires_at is not None and row.lease_expires_at <= now
        states = {State.PREPARED} if kind == "dispatch" else {State.AWAITING_VERIFICATION, State.UNKNOWN}
        due = row.next_attempt_at is not None and row.next_attempt_at <= now
        return row.state in states and due and not self._leased(row, now)

    def _lease(self, row: Operation, now: datetime, lease_seconds: float, owner: str):
        expires = now + timedelta(seconds=lease_seconds)
        row = replace(row, lease_owner=owner, lease_token=row.lease_token + 1, lease_expires_at=expires)
        self._rows[row.id] = row
        return row, Lease(row.id, row.tenant_id, owner, row.lease_token, expires)

    def _current(self, lease: Lease, now: datetime) -> Operation:
        row = self._rows.get(lease.operation_id)
        if (not row or row.tenant_id != lease.tenant_id or row.lease_token != lease.token
                or row.lease_owner != lease.owner or not self._leased(row, now)):
            raise StaleLease(f"lease {lease.token} on {lease.operation_id} is no longer current")
        return row
