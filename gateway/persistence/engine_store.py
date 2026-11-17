"""The engine's `EngineStore` on the PostgreSQL ledger (gateway.db.EngineStore).

Each engine transaction is one ledger transaction, scoped to the caller's tenant with the same
`app.tenant_id` setting the ledger's row-level security uses. Operations are written with their
dispatch outbox entry, so only the durable worker sends them (`queues_dispatch`). Demo connectors
keep their products, orders and returns in their own SQLite fixture, which this store never reads.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib

import psycopg
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from gateway.commerce import ConnectorUnavailable
from gateway.analytics import ANALYTICS_EVENTS
from gateway.db import DEFAULT_POLICY, canonical
from gateway.engine import WORKFLOW_VERSION
from gateway.identity import Grant
from gateway.identity.demo import DEMO_GRANTS
from gateway.workflows.lifecycle import TERMINAL

from .admin import register_version
from .errors import PolicyVersionConflict
from .operation_store import CURRENT_TX, PostgresOperationStore

HELD_TX: ContextVar = ContextVar("engine_store_tx", default=None)

FINAL = tuple(sorted(TERMINAL))


def connector_version(pin: dict) -> str:
    """The immutable version ref an operation pins: the connector identities and fingerprints."""
    return "pin:" + hashlib.sha256(canonical(pin).encode()).hexdigest()


class PostgresEngineStore:
    queues_dispatch = True

    def __init__(self, pool: ConnectionPool):
        self.pool = pool
        self._registered: set[str] = set()

    def register_runtime_versions(self, tenant_id: str, pins: list[dict]) -> None:
        """Record the connector versions a tenant's published connections bind (migration 0009), before any
        operation can pin one. Idempotent; an existing row is never rewritten.

        Inside an engine or worker transaction the insert runs there, in a savepoint: borrowing a second pool
        connection while holding one could starve the pool.
        """
        refs = {connector_version(pin): pin for pin in pins}
        new = {ref: pin for ref, pin in refs.items() if ref not in self._registered}
        if not new:
            return
        held = CURRENT_TX.get() or HELD_TX.get()
        if held is None:
            with self.pool.connection() as conn, conn.transaction():
                self._insert_versions(conn, tenant_id, new)
            self._registered.update(new)
            return
        # Not cached: the held transaction may still roll back.
        with held.transaction():
            bound = held.execute("SELECT current_setting('app.tenant_id', true) AS t").fetchone()["t"]
            self._insert_versions(held, tenant_id, new)
            held.execute("SELECT set_config('app.tenant_id', %s, true)", (bound or "",))

    @staticmethod
    def _insert_versions(conn, tenant_id: str, versions: dict[str, dict]) -> None:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
        for ref, pin in sorted(versions.items()):
            conn.execute("INSERT INTO connector_versions (ref, digest, source, tenant_id, pin) "
                         "VALUES (%s, %s, 'runtime', %s, %s) ON CONFLICT (ref) DO NOTHING",
                         (ref, ref.removeprefix("pin:"), tenant_id, Jsonb(pin)))

    @contextmanager
    def tx(self):
        current = CURRENT_TX.get()
        if current is not None:
            # Inside an operation transition (the worker's preflight guard): read in that transaction.
            yield PostgresEngineTx(current)
            return
        with self.pool.connection() as conn, conn.transaction():
            token = HELD_TX.set(conn)
            try:
                yield PostgresEngineTx(conn)
            finally:
                HELD_TX.reset(token)

    def unprovisioned(self, tenant_ids, pins: list[dict]) -> list[str]:
        """What startup needs that the migration role has not provisioned yet."""
        missing = []
        with self.pool.connection() as conn, conn.transaction():
            for tenant_id in tenant_ids:
                conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
                if not conn.execute("SELECT 1 FROM tenants WHERE id = %s AND policy_version > 0",
                                    (tenant_id,)).fetchone():
                    missing.append(f"tenant {tenant_id}")
            refs = [("workflow_versions", WORKFLOW_VERSION)] + [("connector_versions", connector_version(p)) for p in pins]
            for table, ref in refs:
                if not conn.execute(f"SELECT 1 FROM {table} WHERE ref = %s", (ref,)).fetchone():
                    missing.append(f"{table} {ref}")
        return missing


def demo_grants(profiles) -> list[Grant]:
    """The fixed demo delegations, for mock tenants only: sandbox and live tenants get real grants."""
    mock = {p.tenant_id for p in profiles if p.environment == "mock"}
    return [grant for grant in DEMO_GRANTS if grant.tenant_id in mock]


def provision(owner_dsn: str, tenants: dict[str, str], pins: list[dict], grants=()) -> None:
    """Idempotently create each tenant with the demo's first policy, seed ``grants`` and register the
    pinned versions.

    Runs with the migration/owner role, which alone may insert tenants and version refs.
    """
    with psycopg.connect(owner_dsn) as conn:
        for tenant_id, name in tenants.items():
            created = conn.execute("INSERT INTO tenants (id, name, policy_version) VALUES (%s, %s, 1) "
                                   "ON CONFLICT DO NOTHING RETURNING id", (tenant_id, name)).fetchone()
            if created:
                conn.execute("INSERT INTO policy_versions (tenant_id, version, document, published_by) "
                             "VALUES (%s, 1, %s, 'provisioning')", (tenant_id, Jsonb(DEFAULT_POLICY)))
        for grant in grants:
            conn.execute("INSERT INTO grants (tenant_id, id, client_id, customer_id, scopes, allowed_resources, "
                         "consented_at, expires_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                         (grant.tenant_id, grant.id, grant.client_id, grant.customer_id, sorted(grant.scopes),
                          None if grant.allowed_resources is None else sorted(grant.allowed_resources),
                          grant.consented_at, grant.expires_at))
    register_version(owner_dsn, "workflow", WORKFLOW_VERSION, hashlib.sha256(WORKFLOW_VERSION.encode()).hexdigest())
    for pin in pins:
        ref = connector_version(pin)
        register_version(owner_dsn, "connector", ref, ref.removeprefix("pin:"))


class PostgresEngineTx:
    def __init__(self, conn: psycopg.Connection):
        self.conn, self._tenant = conn, None

    def _q(self, tenant_id: str | None, query: str, params=()):
        if tenant_id is not None and tenant_id != self._tenant:
            self.conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
            self._tenant = tenant_id
        return self.conn.execute(query, params)

    def tenant(self, tenant_id):
        row = self._q(tenant_id, "SELECT id, name FROM tenants WHERE id = %s", (tenant_id,)).fetchone()
        return {"id": row["id"], "name": row["name"], "policy": self.policy(tenant_id)}

    def policy(self, tenant_id, lock=False):
        return self._q(tenant_id, """SELECT p.document FROM tenants t JOIN policy_versions p
                                         ON p.tenant_id = t.id AND p.version = t.policy_version
                                     WHERE t.id = %s""" + (" FOR SHARE OF t" if lock else ""),
                       (tenant_id,)).fetchone()["document"]

    def versions_registered(self, workflow_version, connector_version):
        return self._q(None, "SELECT EXISTS (SELECT 1 FROM workflow_versions WHERE ref = %s) "
                             "AND EXISTS (SELECT 1 FROM connector_versions WHERE ref = %s) AS registered",
                       (workflow_version, connector_version)).fetchone()["registered"]

    def publish_policy(self, tenant_id, policy, expected_version, published_by):
        # The row lock serializes publishers: a concurrent save that committed first leaves no match.
        if self._q(tenant_id, "UPDATE tenants SET policy_version = %s WHERE id = %s AND policy_version = %s",
                   (policy["version"], tenant_id, expected_version)).rowcount != 1:
            raise PolicyVersionConflict(f"policy is no longer at version {expected_version}")
        self._q(tenant_id, "INSERT INTO policy_versions (tenant_id, version, document, published_by) "
                           "VALUES (%s, %s, %s, %s)", (tenant_id, policy["version"], Jsonb(policy), published_by))
        self.invalidate_cache(tenant_id)

    def invalidate_cache(self, tenant_id):
        self._q(tenant_id, "DELETE FROM read_cache WHERE tenant_id = %s", (tenant_id,))

    def write_control(self, tenant_id, lock=False):
        # The dispatch guard already holds the tenant row FOR SHARE (policy(lock=True)), which
        # set_write_control waits on, so a flip commits either before the dispatch marker or after it.
        row = self._q(tenant_id, "SELECT writes_enabled, updated_by, updated_at FROM write_controls "
                                 "WHERE tenant_id = %s", (tenant_id,)).fetchone()
        if row is None:
            return None
        return {"writes_enabled": row["writes_enabled"], "updated_by": row["updated_by"],
                "updated_at": row["updated_at"].isoformat()}

    def set_write_control(self, tenant_id, writes_enabled, updated_by):
        # Lock the tenant, not the control row: a tenant's first pause has no row for the guard to lock.
        self._q(tenant_id, "SELECT 1 FROM tenants WHERE id = %s FOR NO KEY UPDATE", (tenant_id,))
        self._q(tenant_id, """INSERT INTO write_controls (tenant_id, writes_enabled, updated_by) VALUES (%s, %s, %s)
                              ON CONFLICT (tenant_id) DO UPDATE SET writes_enabled = EXCLUDED.writes_enabled,
                                  updated_by = EXCLUDED.updated_by, updated_at = now()""",
                (tenant_id, writes_enabled, updated_by))

    def cached_read(self, tenant_id, key, now_epoch):
        self._q(tenant_id, "DELETE FROM read_cache WHERE tenant_id = %s AND expires_at <= %s", (tenant_id, now_epoch))
        hit = self._q(tenant_id, "SELECT data FROM read_cache WHERE tenant_id = %s AND key = %s AND expires_at > %s",
                      (tenant_id, key, now_epoch)).fetchone()
        return hit["data"] if hit else None

    def cache_read(self, tenant_id, key, data, expires_at):
        self._q(tenant_id, """INSERT INTO read_cache (tenant_id, key, data, expires_at) VALUES (%s, %s, %s, %s)
                              ON CONFLICT (tenant_id, key) DO UPDATE SET data = EXCLUDED.data,
                                  expires_at = EXCLUDED.expires_at""", (tenant_id, key, Jsonb(data), expires_at))

    def append_event(self, tenant_id, intent_id, kind, data, request_id=None):
        self._q(tenant_id, """WITH bumped AS (UPDATE intents SET event_seq = event_seq + 1
                                              WHERE tenant_id = %s AND id = %s RETURNING tenant_id, id, event_seq)
                              INSERT INTO intent_events (tenant_id, intent_id, seq, type, data, request_id)
                              SELECT tenant_id, id, event_seq, %s, %s, %s FROM bumped""",
                (tenant_id, intent_id, kind, Jsonb(data), request_id))

    def events(self, tenant_id, intent_id):
        rows = self._q(tenant_id, "SELECT seq, type, created_at, data, request_id FROM intent_events "
                                  "WHERE tenant_id = %s AND intent_id = %s ORDER BY seq", (tenant_id, intent_id))
        return [{"id": str(r["seq"]), "type": r["type"], "created_at": r["created_at"].isoformat(),
                 "data": r["data"], "request_id": r["request_id"]} for r in rows.fetchall()]

    @staticmethod
    def _intent(row) -> dict | None:
        if row is None:
            return None
        return {key: row[key] for key in ("id", "principal_id", "customer_id", "request_hash", "document")}

    def intent(self, tenant_id, intent_id, lock=False):
        # lock="update" serializes deciders (approve, withdraw); lock=True only blocks a decision meanwhile.
        clause = " FOR UPDATE" if lock == "update" else " FOR SHARE" if lock else ""
        return self._intent(self._q(tenant_id, "SELECT * FROM intents WHERE tenant_id = %s AND id = %s" + clause,
                                    (tenant_id, intent_id)).fetchone())

    def intent_by_key(self, tenant_id, principal_id, idempotency_key):
        # Held until commit: a concurrent retry under the same key waits, then replays the intent this one inserts.
        self._q(tenant_id, "SELECT pg_advisory_xact_lock(hashtextextended(%s, 1))",
                (f"{tenant_id}:{principal_id}:{idempotency_key}",))
        return self._intent(self._q(
            tenant_id, "SELECT * FROM intents WHERE tenant_id = %s AND principal_id = %s AND idempotency_key = %s",
            (tenant_id, principal_id, idempotency_key)).fetchone())

    def recent_intents(self, tenant_id, limit):
        rows = self._q(tenant_id, "SELECT document FROM intents WHERE tenant_id = %s ORDER BY created_at DESC LIMIT %s",
                       (tenant_id, limit)).fetchall()
        return [r["document"] for r in rows]

    def insert_intent(self, doc, idempotency_key, request_hash):
        self._q(doc["tenant_id"], """INSERT INTO intents (tenant_id, id, principal_id, customer_id, idempotency_key,
                                         request_hash, capability, status, policy_version, document, created_at)
                                     VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (doc["tenant_id"], doc["id"], doc["principal_id"], doc["customer_id"], idempotency_key, request_hash,
                 doc["capability"], doc["status"], doc["policy_version"], Jsonb(doc), doc["created_at"]))

    def save_intent(self, doc):
        self._q(doc["tenant_id"], "UPDATE intents SET status = %s, document = %s, version = version + 1, "
                                  "updated_at = now() WHERE tenant_id = %s AND id = %s",
                (doc["status"], Jsonb(doc), doc["tenant_id"], doc["id"]))

    def insert_operation(self, operation, intent_id, now):
        pin = operation["connector_pin"]
        row = self._q(operation["tenant_id"],
                      """INSERT INTO operations (tenant_id, id, intent_id, operation_key, request, grant_id,
                             write_connector_id, verify_connector_id, pin, workflow_version, connector_version,
                             next_attempt_at)
                         VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *""",
                      (operation["tenant_id"], operation["id"], intent_id, operation["idempotency_key"],
                       Jsonb(operation), operation.get("grant_id"), pin["write"], pin["verify"], Jsonb(pin),
                       WORKFLOW_VERSION, connector_version(pin), now)).fetchone()
        PostgresOperationStore._sync_outbox(self.conn, row)

    def intent_operation(self, tenant_id, intent_id):
        return self.operation_row(tenant_id, intent_id)["request"]

    def operation_state(self, tenant_id, intent_id):
        row = self.operation_row(tenant_id, intent_id)
        return (row["state"], row["last_error_class"]) if row else None

    def operation_row(self, tenant_id, intent_id) -> dict | None:
        return self._q(tenant_id, "SELECT * FROM operations WHERE tenant_id = %s AND intent_id = %s",
                       (tenant_id, intent_id)).fetchone()

    def set_operation_state(self, tenant_id, operation_id, state, provider_ref=None):
        # Rows the worker already settled stay as it left them; the database refuses terminal updates.
        row = self._q(tenant_id, f"""UPDATE operations SET state = %s, provider_ref = coalesce(%s, provider_ref),
                                         lease_owner = NULL, lease_expires_at = NULL, next_attempt_at = NULL,
                                         version = version + 1, updated_at = now()
                                     WHERE tenant_id = %s AND id = %s
                                       AND state NOT IN ({', '.join(['%s'] * len(FINAL))}) RETURNING *""",
                      (state, provider_ref, tenant_id, operation_id, *FINAL)).fetchone()
        if row is not None:
            PostgresOperationStore._sync_outbox(self.conn, row)

    def unresolved_operation(self, tenant_id, order_id, prepared_before=None):
        """Whether an earlier operation on this order may still reach or have reached the provider.

        The transaction-scoped lock serializes the check with the insert that follows it, so two
        approvals for one order cannot both see it clear.
        """
        self._q(tenant_id, "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"{tenant_id}:{order_id}",))
        query = (f"SELECT 1 FROM operations WHERE tenant_id = %s AND request ->> 'order_id' = %s"
                 f" AND state NOT IN ({', '.join(['%s'] * len(FINAL))})")
        params = [tenant_id, order_id, *FINAL]
        if prepared_before:
            query += " AND created_at < (SELECT created_at FROM operations WHERE tenant_id = %s AND id = %s)"
            params += [tenant_id, prepared_before]
        return self._q(tenant_id, query, params).fetchone() is not None

    def analytics_rows(self, tenant_id, since, limit):
        intents = self._q(tenant_id, """SELECT i.id, i.principal_id, i.capability, i.status, i.created_at,
                                            i.document -> 'error' ->> 'code' AS error_code,
                                            o.state AS operation_state, o.last_error_class AS operation_error,
                                            o.updated_at AS operation_updated_at
                                     FROM intents i LEFT JOIN operations o
                                       ON o.tenant_id = i.tenant_id AND o.intent_id = i.id
                                     WHERE i.tenant_id = %s AND i.created_at >= %s
                                     ORDER BY i.created_at DESC LIMIT %s""", (tenant_id, since, limit)).fetchall()
        ids = [r["id"] for r in intents]
        events = self._q(tenant_id, """SELECT intent_id, type, created_at, data ->> 'started_at' AS started_at
                                    FROM intent_events
                                    WHERE tenant_id = %s AND intent_id = ANY(%s) AND type = ANY(%s)""",
                         (tenant_id, ids, list(ANALYTICS_EVENTS))).fetchall() if ids else []
        operations = self._q(tenant_id, "SELECT state, created_at FROM operations WHERE tenant_id = %s",
                             (tenant_id,)).fetchall()
        return {"intents": [dict(r) for r in intents], "events": [dict(r) for r in events],
                "operations": [dict(r) for r in operations]}

    def metrics(self, tenant_id):
        def counts(query):
            return {r[0]: r[1] for r in (tuple(row.values()) for row in self._q(tenant_id, query, (tenant_id,)).fetchall())}
        return {
            "by_status": counts("SELECT status, COUNT(*) FROM intents WHERE tenant_id = %s GROUP BY status"),
            "by_capability": counts("SELECT capability, COUNT(*) FROM intents WHERE tenant_id = %s GROUP BY capability"),
            "cache_events": counts("SELECT type, COUNT(*) FROM intent_events WHERE tenant_id = %s "
                                   "AND type IN ('cache.hit', 'cache.miss') GROUP BY type"),
            "operation_states": counts("SELECT state, COUNT(*) FROM operations WHERE tenant_id = %s GROUP BY state"),
        }


def _bound(registry, tenant_id: str, capability: str) -> bool:
    try:
        return registry.tenant(tenant_id).available(capability)
    except ConnectorUnavailable:
        return False


def open_engine_store(database_url: str, migration_database_url: str | None, profiles,
                      registry) -> PostgresEngineStore:
    """Provision (when the owner URL is given), then connect as the application role and check
    that every tenant and pinned version the company profiles need is there."""
    pins = [registry.tenant(p.tenant_id).pin("returns.create") for p in profiles
            if "returns.create" in p.capabilities and _bound(registry, p.tenant_id, "returns.create")]
    if migration_database_url:
        provision(migration_database_url, {p.tenant_id: p.display_name for p in profiles}, pins,
                  demo_grants(profiles))
    from .ledger import create_pool
    pool = create_pool(database_url)
    store = PostgresEngineStore(pool)
    try:
        missing = store.unprovisioned([p.tenant_id for p in profiles], pins)
    except Exception:
        pool.close()
        raise
    if missing:
        pool.close()
        raise RuntimeError("The PostgreSQL ledger is not provisioned for: " + ", ".join(missing)
                           + ". Set GATEWAY_MIGRATION_DATABASE_URL to provision it at startup.")
    if hasattr(registry, "version_registrar"):  # connections published at runtime (gateway/connections)
        registry.version_registrar = store.register_runtime_versions
    return store
