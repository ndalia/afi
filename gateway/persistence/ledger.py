"""Tenant-scoped PostgreSQL ledger. Every method runs in one transaction with `app.tenant_id` set
locally, so row-level security confines it to the authenticated tenant."""
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import uuid

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from .context import TenantContext
from .errors import (PreconditionFailed, ApprovalMismatch, IdempotencyConflict, NotFound, OperationKeyConflict, PermissionDenied,
                     PolicyVersionConflict, StaleWrite)

TERMINAL = frozenset({"verified", "failed", "aborted"})
PARKED = frozenset({"awaiting_verification", "unknown"})
OPERATION_FIELDS = frozenset({
    "provider_ref", "attempt_count", "verify_attempts", "next_attempt_at", "first_dispatched_at",
    "escalated_at", "last_error_class"})


OPERATORS = ("worker", "system", "operator")


def canonical_hash(value) -> str:
    """Stable fingerprint of a JSON-compatible value (sorted keys, no whitespace)."""
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class Claim:
    operation: dict
    lease_token: int
    kind: str


def _reset(conn: psycopg.Connection) -> None:
    conn.execute("DISCARD ALL")


def create_pool(dsn: str, *, min_size: int = 1, max_size: int = 10) -> ConnectionPool:
    """Pool for the application role. Connections are reset with DISCARD ALL on return, so no
    tenant setting, prepared statement, or temporary state leaks between borrowers. Server-side
    prepared statements are disabled so the reset (or a transaction-mode pooler) cannot orphan them."""
    return ConnectionPool(dsn, min_size=min_size, max_size=max_size, reset=_reset, open=True,
                          kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": None})


class Ledger:
    def __init__(self, pool: ConnectionPool):
        self.pool = pool

    @contextmanager
    def _tx(self, ctx: TenantContext | None):
        if ctx is not None and not isinstance(ctx, TenantContext):
            raise TypeError("an authenticated TenantContext is required")
        with self.pool.connection() as conn, conn.transaction():
            if ctx is not None:
                conn.execute("SELECT set_config('app.tenant_id', %s, true)", (ctx.tenant_id,))
            yield conn

    @staticmethod
    def _require(ctx: TenantContext, *roles: str) -> None:
        if ctx.role not in roles:
            raise PermissionDenied(f"{ctx.role} may not perform this action")

    # Intents and events

    def accept_intent(self, ctx: TenantContext, *, idempotency_key: str, capability: str,
                      request: dict, intent_id: str | None = None) -> tuple[dict, bool]:
        """Persist a new intent, or return the original for a retry with the same request.
        Concurrent duplicates serialize on the unique key; a changed request raises."""
        self._require(ctx, "agent")
        request_hash = canonical_hash({"capability": capability, "request": request})
        with self._tx(ctx) as conn:
            row = conn.execute(
                """INSERT INTO intents (tenant_id, id, principal_id, customer_id, idempotency_key, request_hash,
                       capability, status, policy_version, document)
                   SELECT %s, %s, %s, %s, %s, %s, %s, 'accepted', t.policy_version, %s FROM tenants t WHERE t.id = %s
                   ON CONFLICT (tenant_id, principal_id, idempotency_key) DO NOTHING RETURNING *""",
                (ctx.tenant_id, intent_id or "int_" + uuid.uuid4().hex, ctx.principal_id, ctx.customer_id,
                 idempotency_key, request_hash, capability, Jsonb(request), ctx.tenant_id)).fetchone()
            if row:
                self._append(conn, ctx, row["id"], "intent.accepted", {"capability": capability})
                return row, True
            row = conn.execute("SELECT * FROM intents WHERE tenant_id = %s AND principal_id = %s AND idempotency_key = %s",
                               (ctx.tenant_id, ctx.principal_id, idempotency_key)).fetchone()
            if row is None:
                raise NotFound("tenant is not provisioned")
            if row["request_hash"] != request_hash or row["customer_id"] != ctx.customer_id:
                raise IdempotencyConflict("idempotency key was used for a different request")
            return row, False

    def get_intent(self, ctx: TenantContext, intent_id: str) -> dict:
        with self._tx(ctx) as conn:
            return self._intent(conn, ctx, intent_id)

    def _intent(self, conn, ctx: TenantContext, intent_id: str, lock: bool = False) -> dict:
        row = conn.execute("SELECT * FROM intents WHERE tenant_id = %s AND id = %s" + (" FOR UPDATE" if lock else ""),
                           (ctx.tenant_id, intent_id)).fetchone()
        if row is None or (ctx.role == "agent" and (row["principal_id"], row["customer_id"]) !=
                           (ctx.principal_id, ctx.customer_id)):
            raise NotFound("intent not found")
        return row

    def update_intent(self, ctx: TenantContext, intent_id: str, *, expected_version: int, status: str,
                      document: dict | None = None, event: tuple[str, dict] | None = None) -> dict:
        """Optimistic save: raises StaleWrite if the intent changed since `expected_version`."""
        with self._tx(ctx) as conn:
            current = self._intent(conn, ctx, intent_id, lock=True)
            if current["version"] != expected_version:
                raise StaleWrite(f"intent is at version {current['version']}, not {expected_version}")
            row = conn.execute(
                """UPDATE intents SET status = %s, document = coalesce(%s, document), version = version + 1,
                       updated_at = now() WHERE tenant_id = %s AND id = %s RETURNING *""",
                (status, Jsonb(document) if document is not None else None, ctx.tenant_id, intent_id)).fetchone()
            if event:
                self._append(conn, ctx, intent_id, *event)
            return row

    def append_event(self, ctx: TenantContext, intent_id: str, type: str, data: dict | None = None) -> int:
        with self._tx(ctx) as conn:
            self._intent(conn, ctx, intent_id)
            return self._append(conn, ctx, intent_id, type, data or {})

    @staticmethod
    def _append(conn, ctx: TenantContext, intent_id: str, type: str, data: dict) -> int:
        seq = conn.execute("UPDATE intents SET event_seq = event_seq + 1 WHERE tenant_id = %s AND id = %s "
                           "RETURNING event_seq", (ctx.tenant_id, intent_id)).fetchone()["event_seq"]
        conn.execute("INSERT INTO intent_events (tenant_id, intent_id, seq, type, data) VALUES (%s, %s, %s, %s, %s)",
                     (ctx.tenant_id, intent_id, seq, type, Jsonb(data)))
        return seq

    def events(self, ctx: TenantContext, intent_id: str) -> list[dict]:
        with self._tx(ctx) as conn:
            self._intent(conn, ctx, intent_id)
            return conn.execute("SELECT * FROM intent_events WHERE tenant_id = %s AND intent_id = %s ORDER BY seq",
                                (ctx.tenant_id, intent_id)).fetchall()

    # Policy, plans, approvals

    def current_policy(self, ctx: TenantContext) -> dict:
        with self._tx(ctx) as conn:
            row = conn.execute("""SELECT p.* FROM tenants t JOIN policy_versions p
                                  ON p.tenant_id = t.id AND p.version = t.policy_version WHERE t.id = %s""",
                               (ctx.tenant_id,)).fetchone()
            if row is None:
                raise NotFound("tenant has no published policy")
            return row

    def publish_policy(self, ctx: TenantContext, *, expected_version: int, document: dict) -> int:
        """Publish an immutable new policy version if `expected_version` is still current, and mark
        every pending approval issued under an older version stale."""
        self._require(ctx, "operator")
        with self._tx(ctx) as conn:
            row = conn.execute("UPDATE tenants SET policy_version = policy_version + 1 WHERE id = %s "
                               "AND policy_version = %s RETURNING policy_version",
                               (ctx.tenant_id, expected_version)).fetchone()
            if row is None:
                raise PolicyVersionConflict(f"policy is no longer at version {expected_version}")
            version = row["policy_version"]
            conn.execute("INSERT INTO policy_versions (tenant_id, version, document, published_by) VALUES (%s, %s, %s, %s)",
                         (ctx.tenant_id, version, Jsonb(document), ctx.principal_id))
            conn.execute("""UPDATE approvals SET status = 'stale', decided_at = now(), decided_by = %s
                            WHERE tenant_id = %s AND status = 'pending' AND policy_version < %s""",
                         ("policy:" + str(version), ctx.tenant_id, version))
            return version

    def save_plan(self, ctx: TenantContext, intent_id: str, *, document: dict, workflow_version: str,
                  connector_version: str) -> dict:
        """Store an immutable plan pinned to the current policy and to registered workflow/connector versions."""
        with self._tx(ctx) as conn:
            self._intent(conn, ctx, intent_id)
            policy_version = conn.execute("SELECT policy_version FROM tenants WHERE id = %s",
                                          (ctx.tenant_id,)).fetchone()["policy_version"]
            plan_hash = canonical_hash({"document": document, "policy_version": policy_version,
                                        "workflow_version": workflow_version, "connector_version": connector_version})
            row = conn.execute(
                """INSERT INTO plans (tenant_id, id, intent_id, plan_hash, document, policy_version,
                       workflow_version, connector_version)
                   SELECT %s, %s, %s, %s, %s, policy_version, %s, %s FROM tenants WHERE id = %s
                   ON CONFLICT (tenant_id, intent_id, plan_hash) DO NOTHING RETURNING *""",
                (ctx.tenant_id, "pln_" + uuid.uuid4().hex, intent_id, plan_hash, Jsonb(document), workflow_version,
                 connector_version, ctx.tenant_id)).fetchone()
            return row or conn.execute("SELECT * FROM plans WHERE tenant_id = %s AND intent_id = %s AND plan_hash = %s",
                                       (ctx.tenant_id, intent_id, plan_hash)).fetchone()

    def request_approval(self, ctx: TenantContext, plan_id: str, *, constraints: dict, ttl_seconds: int) -> dict:
        with self._tx(ctx) as conn:
            plan = conn.execute("SELECT * FROM plans WHERE tenant_id = %s AND id = %s", (ctx.tenant_id, plan_id)).fetchone()
            if plan is None:
                raise NotFound("plan not found")
            intent = self._intent(conn, ctx, plan["intent_id"])
            return conn.execute(
                """INSERT INTO approvals (tenant_id, id, intent_id, plan_id, plan_hash, policy_version, principal_id,
                       customer_id, constraints, expires_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, now() + make_interval(secs => %s)) RETURNING *""",
                (ctx.tenant_id, "apr_" + uuid.uuid4().hex, intent["id"], plan_id, plan["plan_hash"],
                 plan["policy_version"], intent["principal_id"], intent["customer_id"], Jsonb(constraints),
                 ttl_seconds)).fetchone()

    def decide_approval(self, ctx: TenantContext, approval_id: str, *, plan_hash: str, approve: bool) -> dict:
        """Approve or deny the exact plan hash. An expired approval, or one issued under a superseded
        policy, is closed as expired/stale instead of being approved."""
        self._require(ctx, "operator")
        with self._tx(ctx) as conn:
            row = conn.execute(
                """SELECT a.*, a.expires_at <= now() AS expired, t.policy_version AS current_policy
                   FROM approvals a JOIN tenants t ON t.id = a.tenant_id
                   WHERE a.tenant_id = %s AND a.id = %s FOR UPDATE OF a""", (ctx.tenant_id, approval_id)).fetchone()
            if row is None:
                raise NotFound("approval not found")
            if row["status"] != "pending":
                raise StaleWrite(f"approval is already {row['status']}")
            if row["plan_hash"] != plan_hash:
                raise ApprovalMismatch("decision does not match the plan awaiting approval")
            status = ("expired" if row["expired"] else "stale" if row["policy_version"] != row["current_policy"]
                      else "approved" if approve else "denied")
            return conn.execute("""UPDATE approvals SET status = %s, decided_by = %s, decided_at = now()
                                   WHERE tenant_id = %s AND id = %s RETURNING *""",
                                (status, ctx.principal_id, ctx.tenant_id, approval_id)).fetchone()

    # Operations and the transactional outbox

    def prepare_operation(self, ctx: TenantContext, intent_id: str, *, operation_key: str, request: dict,
                          plan_id: str, approval_id: str | None, write_connector_id: str,
                          verify_connector_id: str, pin: dict | None = None) -> tuple[dict, bool]:
        """Persist the operation and its dispatch outbox entry in one transaction before any external
        write. The plan's pinned versions are copied; an approval must be approved, unexpired, for this
        plan, and under the current policy. A repeat with the same key and request returns the original."""
        with self._tx(ctx) as conn:
            intent = self._intent(conn, ctx, intent_id, lock=True)
            existing = conn.execute("SELECT * FROM operations WHERE tenant_id = %s AND (intent_id = %s OR operation_key = %s)",
                                    (ctx.tenant_id, intent_id, operation_key)).fetchone()
            if existing:
                if (existing["intent_id"], existing["operation_key"], existing["request"]) != (intent_id, operation_key, request):
                    raise OperationKeyConflict("intent or operation key already has a different operation")
                return existing, False
            plan = conn.execute("SELECT p.*, t.policy_version AS current_policy FROM plans p JOIN tenants t ON t.id = p.tenant_id "
                                "WHERE p.tenant_id = %s AND p.id = %s AND p.intent_id = %s",
                                (ctx.tenant_id, plan_id, intent_id)).fetchone()
            if plan is None:
                raise NotFound("plan not found for intent")
            if plan["policy_version"] != plan["current_policy"]:
                raise PolicyVersionConflict("plan was made under a superseded policy")
            if approval_id is not None:
                approval = conn.execute(
                    "SELECT *, expires_at > now() AS live FROM approvals WHERE tenant_id = %s AND id = %s FOR SHARE",
                    (ctx.tenant_id, approval_id)).fetchone()
                if (approval is None or approval["status"] != "approved" or not approval["live"]
                        or approval["plan_id"] != plan_id or approval["plan_hash"] != plan["plan_hash"]
                        or approval["policy_version"] != plan["current_policy"]):
                    raise ApprovalMismatch("approval does not authorize this plan now")
            try:
                row = conn.execute(
                    """INSERT INTO operations (tenant_id, id, intent_id, approval_id, operation_key, request, grant_id,
                           write_connector_id, verify_connector_id, pin, workflow_version, connector_version)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *""",
                    (ctx.tenant_id, "op_" + uuid.uuid4().hex, intent_id, approval_id, operation_key, Jsonb(request),
                     ctx.grant_id, write_connector_id, verify_connector_id, None if pin is None else Jsonb(pin),
                     plan["workflow_version"],
                     plan["connector_version"])).fetchone()
            except psycopg.errors.UniqueViolation as exc:
                raise OperationKeyConflict("operation key was taken concurrently by another intent") from exc
            conn.execute("INSERT INTO outbox (tenant_id, operation_id, kind) VALUES (%s, %s, 'dispatch')",
                         (ctx.tenant_id, row["id"]))
            self._append(conn, ctx, intent["id"], "operation.prepared", {"operation_id": row["id"]})
            return row, True

    def get_operation(self, ctx: TenantContext, op_id: str) -> dict:
        with self._tx(ctx) as conn:
            row = conn.execute("SELECT * FROM operations WHERE tenant_id = %s AND id = %s", (ctx.tenant_id, op_id)).fetchone()
            if row is None:
                raise NotFound("operation not found")
            self._intent(conn, ctx, row["intent_id"])
            return row

    def claim_outbox(self, worker_id: str, kind: str, lease_seconds: int, limit: int = 10) -> list[Claim]:
        """Lease due outbox entries across tenants. Each claim increments the operation's monotonic
        fencing token; a worker whose lease expired and was re-claimed can no longer transition it."""
        claims = []
        with self._tx(None) as conn:
            picked = conn.execute(
                """WITH due AS (
                       SELECT id FROM outbox WHERE kind = %s AND completed_at IS NULL AND available_at <= now()
                         AND (lease_expires_at IS NULL OR lease_expires_at <= now())
                       ORDER BY available_at, id LIMIT %s FOR UPDATE SKIP LOCKED)
                   UPDATE outbox o SET lease_owner = %s, attempts = attempts + 1,
                       lease_expires_at = now() + make_interval(secs => %s)
                   FROM due WHERE o.id = due.id RETURNING o.*""",
                (kind, limit, worker_id, lease_seconds)).fetchall()
            for entry in picked:
                conn.execute("SELECT set_config('app.tenant_id', %s, true)", (entry["tenant_id"],))
                if conn.execute("SELECT 1 FROM operations WHERE tenant_id = %s AND id = %s FOR UPDATE SKIP LOCKED",
                                (entry["tenant_id"], entry["operation_id"])).fetchone() is None:
                    conn.execute("UPDATE outbox SET lease_owner = NULL, lease_expires_at = NULL, attempts = attempts - 1 "
                                 "WHERE id = %s", (entry["id"],))
                    continue
                op = conn.execute(
                    """UPDATE operations SET lease_owner = %s, lease_token = lease_token + 1, lease_expires_at = %s,
                           updated_at = now()
                       WHERE tenant_id = %s AND id = %s AND state NOT IN ('verified', 'failed', 'aborted') RETURNING *""",
                    (worker_id, entry["lease_expires_at"], entry["tenant_id"], entry["operation_id"])).fetchone()
                if op is None:
                    conn.execute("UPDATE outbox SET completed_at = now() WHERE id = %s", (entry["id"],))
                else:
                    conn.execute("UPDATE outbox SET lease_token = %s WHERE id = %s", (op["lease_token"], entry["id"]))
                    claims.append(Claim(op, op["lease_token"], kind))
        return claims

    def transition_operation(self, ctx: TenantContext, op_id: str, expected_state: str, to_state: str,
                             lease_token: int | None = None,
                             guard: Callable[[dict], list[str]] | None = None, **fields) -> bool:
        """Compare-and-set the operation state. Returns False, without raising, when the state or
        the unexpired lease no longer match. Moving to awaiting_verification/unknown queues a verify
        entry; terminal and escalated states close the outbox and release the lease. The row is locked first;
        then, in the same transaction, moving to dispatching re-checks the grant and `guard(row)` runs. Any
        reasons raise PreconditionFailed and nothing is written."""
        self._require(ctx, *OPERATORS)
        if expected_state in TERMINAL:
            return False
        unknown = set(fields) - OPERATION_FIELDS
        if unknown:
            raise ValueError(f"unsupported operation fields: {sorted(unknown)}")
        assignments = ["state = %s", "version = version + 1", "updated_at = now()"]
        params: list = [to_state]
        for name, value in fields.items():
            assignments.append(f"{name} = %s")
            params.append(value)
        if to_state == "dispatching":
            assignments.append("first_dispatched_at = coalesce(first_dispatched_at, now())")
        if to_state == "escalated":
            assignments.append("escalated_at = coalesce(escalated_at, now())")
        if to_state != "dispatching":
            assignments += ["lease_owner = NULL", "lease_expires_at = NULL"]
        fence = " AND lease_token = %s AND lease_expires_at > now()" if lease_token is not None else ""
        fence_params = (lease_token,) if lease_token is not None else ()
        with self._tx(ctx) as conn:
            current = conn.execute(f"SELECT * FROM operations WHERE tenant_id = %s AND id = %s AND state = %s{fence} "
                                   "FOR UPDATE", (ctx.tenant_id, op_id, expected_state, *fence_params)).fetchone()
            if current is None:
                return False
            reasons = self._grant_reasons(conn, ctx.tenant_id, current["grant_id"]) if to_state == "dispatching" else []
            if guard is not None:
                reasons += guard(current)
            if reasons:
                raise PreconditionFailed(reasons)
            still_leased = " AND lease_expires_at > clock_timestamp()" if lease_token is not None else ""
            row = conn.execute(f"UPDATE operations SET {', '.join(assignments)} WHERE tenant_id = %s AND id = %s"
                               f"{still_leased} RETURNING *", (*params, ctx.tenant_id, op_id)).fetchone()
            if row is None:
                return False
            if to_state != "dispatching":
                conn.execute("UPDATE outbox SET completed_at = now() WHERE tenant_id = %s AND operation_id = %s "
                             "AND completed_at IS NULL AND (kind = 'dispatch' OR %s)",
                             (ctx.tenant_id, op_id, to_state not in PARKED))
            if to_state in PARKED:
                conn.execute("""INSERT INTO outbox (tenant_id, operation_id, kind, available_at)
                                VALUES (%s, %s, 'verify', coalesce(%s, now()))
                                ON CONFLICT (tenant_id, operation_id, kind) WHERE completed_at IS NULL
                                DO UPDATE SET available_at = EXCLUDED.available_at, lease_owner = NULL,
                                    lease_expires_at = NULL""",
                             (ctx.tenant_id, op_id, row["next_attempt_at"]))
            self._append(conn, ctx, row["intent_id"], "operation." + to_state, {"operation_id": op_id})
            return True

    @staticmethod
    def _grant_reasons(conn, tenant_id: str, grant_id: str | None) -> list[str]:
        """Hold the grant FOR SHARE until commit: a revoke (FOR UPDATE) that committed first is seen here,
        and one that starts later waits for this dispatch decision."""
        if grant_id is None:
            return []
        grant = conn.execute("SELECT revoked_at IS NULL AND expires_at > now() AS live FROM grants "
                             "WHERE tenant_id = %s AND id = %s FOR SHARE", (tenant_id, grant_id)).fetchone()
        return [] if grant is not None and grant["live"] else [f"grant {grant_id} is revoked, expired or missing"]

    def schedule(self, ctx: TenantContext, op_id: str, next_attempt_at: datetime,
                 lease_token: int | None = None) -> bool:
        """Release the lease and make the operation's open outbox entries due at `next_attempt_at`."""
        self._require(ctx, *OPERATORS)
        fence = " AND lease_token = %s AND lease_expires_at > now()" if lease_token is not None else ""
        with self._tx(ctx) as conn:
            row = conn.execute(f"""UPDATE operations SET next_attempt_at = %s, lease_owner = NULL,
                                       lease_expires_at = NULL, updated_at = now()
                                   WHERE tenant_id = %s AND id = %s AND state NOT IN ('verified', 'failed', 'aborted'){fence}
                                   RETURNING id""",
                               (next_attempt_at, ctx.tenant_id, op_id, *((lease_token,) if lease_token is not None else ()))).fetchone()
            if row is None:
                return False
            conn.execute("""UPDATE outbox SET available_at = %s, lease_owner = NULL,
                                lease_expires_at = NULL WHERE tenant_id = %s AND operation_id = %s AND completed_at IS NULL""",
                         (next_attempt_at, ctx.tenant_id, op_id))
            return True

    def record_evidence(self, ctx: TenantContext, op_id: str, *, outcome: str, connector_id: str, document: dict) -> int:
        """Append immutable verification evidence observed from the authoritative source."""
        self._require(ctx, *OPERATORS)
        with self._tx(ctx) as conn:
            return conn.execute("""INSERT INTO verification_evidence (tenant_id, operation_id, outcome, connector_id, document)
                                   VALUES (%s, %s, %s, %s, %s) RETURNING id""",
                                (ctx.tenant_id, op_id, outcome, connector_id, Jsonb(document))).fetchone()["id"]

    def evidence(self, ctx: TenantContext, op_id: str) -> list[dict]:
        with self._tx(ctx) as conn:
            op = conn.execute("SELECT intent_id FROM operations WHERE tenant_id = %s AND id = %s",
                              (ctx.tenant_id, op_id)).fetchone()
            if op is None:
                raise NotFound("operation not found")
            self._intent(conn, ctx, op["intent_id"])
            return conn.execute("SELECT * FROM verification_evidence WHERE tenant_id = %s AND operation_id = %s ORDER BY id",
                                (ctx.tenant_id, op_id)).fetchall()


__all__ = ["Ledger", "Claim", "create_pool", "canonical_hash", "TERMINAL"]
