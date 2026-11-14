"""PostgreSQL implementation of the worker's `OperationStore` (gateway.workers.ports).

The operations row holds the state, lease and fencing token; the outbox is its cross-tenant due
index, kept in step after every write, so workers claim across tenants without reading tenant data
outside row-level security. Lease and due checks use the caller's `now`, as the contract requires.
"""
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import fields as dataclass_fields
from datetime import datetime, timedelta
from typing import Any

from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from gateway.workers.commerce import PIN
from gateway.workers.ports import ClaimKind, IdempotencyConflict, Lease, Operation, PreconditionFailed, StaleLease
from gateway.workflows.lifecycle import RECONCILABLE, TERMINAL, Event, State, advance

from .errors import OperationKeyConflict

COLUMNS = tuple(f.name for f in dataclass_fields(Operation))
WRITABLE = frozenset(COLUMNS) - {"id", "tenant_id", "intent_id", "operation_key", "request", "state",
                                 "write_connector_id", "verify_connector_id", "workflow_version",
                                 "connector_version", "lease_owner", "lease_token", "lease_expires_at"}
CANDIDATES = 10
# The open transaction of the current OperationStore call. A transition guard that reads the ledger
# (the engine's dispatch facts) reuses it, so its reads share the row and grant locks the write holds.
CURRENT_TX: ContextVar = ContextVar("operation_store_tx", default=None)


def to_operation(row: dict) -> Operation:
    """Rows prepared by `Ledger.prepare_operation` keep the connector pin in its own column; the worker reads it
    from the request (gateway.workers.commerce.PIN)."""
    request = row["request"]
    if row["pin"] is not None and PIN not in request:
        request = {**request, PIN: row["pin"]}
    return Operation(**{name: row[name] for name in COLUMNS} | {"state": State(row["state"]), "request": request})


class PostgresOperationStore:
    def __init__(self, pool: ConnectionPool):
        self.pool = pool

    @contextmanager
    def _tx(self, tenant_id: str | None = None):
        with self.pool.connection() as conn, conn.transaction():
            if tenant_id is not None:
                self._scope(conn, tenant_id)
            token = CURRENT_TX.set(conn)
            try:
                yield conn
            finally:
                CURRENT_TX.reset(token)

    @staticmethod
    def _scope(conn, tenant_id: str) -> None:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))

    def enqueue(self, operation: Operation, now: datetime) -> Operation:
        with self._tx(operation.tenant_id) as conn:
            row = conn.execute(
                """INSERT INTO operations (tenant_id, id, intent_id, operation_key, request, write_connector_id,
                       verify_connector_id, workflow_version, connector_version, next_attempt_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING *""",
                (operation.tenant_id, operation.id, operation.intent_id, operation.operation_key,
                 Jsonb(operation.request), operation.write_connector_id, operation.verify_connector_id,
                 operation.workflow_version, operation.connector_version, operation.next_attempt_at or now),
            ).fetchone()
            if row is None:
                row = conn.execute("SELECT * FROM operations WHERE tenant_id = %s AND operation_key = %s",
                                   (operation.tenant_id, operation.operation_key)).fetchone()
                if row is None:
                    raise OperationKeyConflict(f"{operation.intent_id} already has an operation under another key")
                existing = to_operation(row)
                if existing.request != operation.request:
                    raise IdempotencyConflict(f"{operation.operation_key} is bound to a different request")
                return existing
            self._sync_outbox(conn, row)
            return to_operation(row)

    def get(self, tenant_id: str, operation_id: str) -> Operation | None:
        with self._tx(tenant_id) as conn:
            row = conn.execute("SELECT * FROM operations WHERE tenant_id = %s AND id = %s",
                               (tenant_id, operation_id)).fetchone()
            return to_operation(row) if row else None

    def claim(self, kind: ClaimKind, now: datetime, lease_seconds: float,
              owner: str) -> tuple[Operation, Lease] | None:
        with self._tx() as conn:
            due = conn.execute(
                """SELECT tenant_id, operation_id, available_at FROM outbox
                   WHERE kind = %s AND completed_at IS NULL AND available_at <= %s
                     AND (lease_expires_at IS NULL OR lease_expires_at <= %s)
                   ORDER BY available_at, id LIMIT %s FOR UPDATE SKIP LOCKED""",
                (kind, now, now, CANDIDATES)).fetchall()
            for entry in due:
                self._scope(conn, entry["tenant_id"])
                # SKIP LOCKED: a row mid-transition is not claimable now, and waiting here could deadlock.
                row = conn.execute("SELECT * FROM operations WHERE tenant_id = %s AND id = %s FOR UPDATE SKIP LOCKED",
                                   (entry["tenant_id"], entry["operation_id"])).fetchone()
                if row is not None and self._claimable(row, kind, now):
                    return self._lease(conn, row, now, lease_seconds, owner, due_at=entry["available_at"])
        return None

    def claim_for_reconciliation(self, tenant_id: str, operation_id: str, now: datetime, lease_seconds: float,
                                 owner: str) -> tuple[Operation, Lease] | None:
        with self._tx(tenant_id) as conn:
            row = conn.execute("SELECT * FROM operations WHERE tenant_id = %s AND id = %s FOR UPDATE SKIP LOCKED",
                               (tenant_id, operation_id)).fetchone()
            if row is None or self._leased(row, now):
                return None
            if State(row["state"]) not in RECONCILABLE | {State.DISPATCHING}:
                return None
            return self._lease(conn, row, now, lease_seconds, owner)

    def transition(self, lease: Lease, expected: State, event: Event, now: datetime, *, release: bool = False,
                   guard: Callable[[Operation], list[str]] | None = None, **fields: Any) -> Operation:
        self._check_fields(fields)
        with self._tx(lease.tenant_id) as conn:
            row = self._current(conn, lease, now)
            if row["state"] != State(expected):
                raise StaleLease(f"{row['id']} is {row['state']}, expected {State(expected).value}")
            target = advance(State(row["state"]), event)
            reasons = self._grant_reasons(conn, row, now) if target is State.DISPATCHING else []
            if guard is not None:
                reasons += guard(to_operation(row))
            if reasons:
                raise PreconditionFailed(reasons)
            if release or target in TERMINAL:
                fields.update(lease_owner=None, lease_expires_at=None)
            if target is State.ESCALATED:
                fields.update(escalated_at=now, next_attempt_at=None)
            updated = self._update(conn, row, state=target.value, **fields)
            conn.execute(
                """WITH bumped AS (UPDATE intents SET event_seq = event_seq + 1 WHERE tenant_id = %s AND id = %s
                                   RETURNING tenant_id, id, event_seq)
                   INSERT INTO intent_events (tenant_id, intent_id, seq, type, data)
                   SELECT tenant_id, id, event_seq, %s, %s FROM bumped""",
                (row["tenant_id"], row["intent_id"], "operation." + target.value,
                 Jsonb({"operation_id": row["id"], "from": row["state"], "event": Event(event).value,
                        "to": target.value, "at": now.isoformat()})))
            return to_operation(updated)

    def schedule(self, lease: Lease, next_attempt_at: datetime | None, now: datetime, **fields: Any) -> Operation:
        self._check_fields(fields)
        with self._tx(lease.tenant_id) as conn:
            row = self._current(conn, lease, now)
            return to_operation(self._update(conn, row, next_attempt_at=next_attempt_at, lease_owner=None,
                                             lease_expires_at=None, **fields))

    def history(self, tenant_id: str, operation_id: str) -> list[tuple[str, str, str, datetime]]:
        with self._tx(tenant_id) as conn:
            rows = conn.execute(
                """SELECT e.data FROM intent_events e JOIN operations o
                       ON o.tenant_id = e.tenant_id AND o.intent_id = e.intent_id
                   WHERE o.tenant_id = %s AND o.id = %s AND e.data ->> 'operation_id' = o.id AND e.data ? 'event'
                   ORDER BY e.seq""", (tenant_id, operation_id)).fetchall()
        return [(d["from"], d["event"], d["to"], datetime.fromisoformat(d["at"])) for d in (r["data"] for r in rows)]

    @staticmethod
    def _check_fields(fields: dict) -> None:
        unknown = set(fields) - WRITABLE
        if unknown:
            raise ValueError(f"unsupported operation fields: {sorted(unknown)}")

    @staticmethod
    def _leased(row: dict, now: datetime) -> bool:
        return row["lease_expires_at"] is not None and row["lease_expires_at"] > now

    def _claimable(self, row: dict, kind: ClaimKind, now: datetime) -> bool:
        state = State(row["state"])
        if kind == "verify" and state is State.DISPATCHING:
            return row["lease_expires_at"] is not None and row["lease_expires_at"] <= now
        states = {State.PREPARED} if kind == "dispatch" else {State.AWAITING_VERIFICATION, State.UNKNOWN}
        return state in states and not self._leased(row, now)

    def _lease(self, conn, row: dict, now: datetime, lease_seconds: float, owner: str,
               due_at: datetime | None = None) -> tuple[Operation, Lease]:
        expires = now + timedelta(seconds=lease_seconds)
        # Rows prepared by Ledger.prepare_operation are due when their outbox entry is.
        updated = self._update(conn, row, lease_owner=owner, lease_token=row["lease_token"] + 1,
                               lease_expires_at=expires, next_attempt_at=row["next_attempt_at"] or due_at)
        return to_operation(updated), Lease(row["id"], row["tenant_id"], owner, updated["lease_token"], expires)

    def _current(self, conn, lease: Lease, now: datetime) -> dict:
        row = conn.execute("SELECT * FROM operations WHERE tenant_id = %s AND id = %s FOR UPDATE",
                           (lease.tenant_id, lease.operation_id)).fetchone()
        if (row is None or row["lease_token"] != lease.token or row["lease_owner"] != lease.owner
                or not self._leased(row, now)):
            raise StaleLease(f"lease {lease.token} on {lease.operation_id} is no longer current")
        return row

    @staticmethod
    def _grant_reasons(conn, row: dict, now: datetime) -> list[str]:
        """Hold the grant FOR SHARE with the dispatching write: a revoke (FOR UPDATE) that committed first wins."""
        if row["grant_id"] is None:
            return []
        grant = conn.execute("SELECT revoked_at, expires_at FROM grants WHERE tenant_id = %s AND id = %s FOR SHARE",
                             (row["tenant_id"], row["grant_id"])).fetchone()
        if grant is None or grant["revoked_at"] is not None or grant["expires_at"] <= now:
            return [f"grant {row['grant_id']} is revoked, expired or missing"]
        return []

    def _update(self, conn, row: dict, **values: Any) -> dict:
        assignments = ", ".join(f"{name} = %s" for name in values)
        updated = conn.execute(
            f"UPDATE operations SET {assignments}, version = version + 1, updated_at = now() "
            "WHERE tenant_id = %s AND id = %s RETURNING *",
            (*values.values(), row["tenant_id"], row["id"])).fetchone()
        self._sync_outbox(conn, updated)
        return updated

    @staticmethod
    def _sync_outbox(conn, row: dict) -> None:
        """Keep one open outbox entry per kind the row can next be claimed for, due when the row is."""
        state = State(row["state"])
        due = {"dispatch": row["next_attempt_at"] if state is State.PREPARED else None,
               "verify": (row["lease_expires_at"] if state is State.DISPATCHING
                          else row["next_attempt_at"] if state in (State.AWAITING_VERIFICATION, State.UNKNOWN)
                          else None)}
        for kind, available_at in due.items():
            if available_at is None:
                conn.execute("UPDATE outbox SET completed_at = now() WHERE tenant_id = %s AND operation_id = %s "
                             "AND kind = %s AND completed_at IS NULL", (row["tenant_id"], row["id"], kind))
                continue
            conn.execute(
                """INSERT INTO outbox (tenant_id, operation_id, kind, available_at, lease_owner, lease_token,
                       lease_expires_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (tenant_id, operation_id, kind) WHERE completed_at IS NULL
                   DO UPDATE SET available_at = EXCLUDED.available_at, lease_owner = EXCLUDED.lease_owner,
                       lease_token = EXCLUDED.lease_token, lease_expires_at = EXCLUDED.lease_expires_at""",
                (row["tenant_id"], row["id"], kind, available_at, row["lease_owner"], row["lease_token"],
                 row["lease_expires_at"]))
