"""PostgreSQL storage for company-agent requests (migration 0010), the same interface as ``AgentStore``.

Runs as the application role under row-level security: every transaction sets ``app.tenant_id`` from the
authenticated actor, and every query also filters by principal (and customer on load). ``request_lock``
serializes changes to one request across gateway processes with a transaction-scoped advisory lock, held on
a connection from a separate pool so a waiting request never starves the pool its own work needs.
"""
from contextlib import contextmanager
from datetime import datetime

from psycopg.types.json import Jsonb

from gateway.persistence.ledger import create_pool

LOCK_POOL_SIZE = 8


class PostgresAgentStore:
    def __init__(self, pool, *, lock_pool=None):
        self.pool = pool
        self.lock_pool = lock_pool or create_pool(pool.conninfo, max_size=LOCK_POOL_SIZE)

    def close(self):
        self.lock_pool.close()

    @contextmanager
    def _tx(self, pool, tenant_id):
        with pool.connection() as conn, conn.transaction():
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
            yield conn

    @contextmanager
    def request_lock(self, actor, request_id: str):
        with self._tx(self.lock_pool, actor.tenant_id) as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                         (f"afi.agent_request:{actor.tenant_id}:{request_id}",))
            yield

    def insert(self, actor, key: str, request_hash: str, doc: dict) -> tuple[dict, str] | None:
        """Insert a new request, or return the existing (document, hash) for this key."""
        with self._tx(self.pool, actor.tenant_id) as conn:
            inserted = conn.execute(
                "INSERT INTO agent_requests (tenant_id, id, principal_id, customer_id, request_key, request_hash,"
                " document, created_at, updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (tenant_id, principal_id, request_key) DO NOTHING RETURNING id",
                (actor.tenant_id, doc["id"], actor.principal_id, actor.customer_id, key, request_hash, Jsonb(doc),
                 datetime.fromisoformat(doc["created_at"]), datetime.fromisoformat(doc["updated_at"]))).fetchone()
            if inserted:
                return None
            row = conn.execute("SELECT document, request_hash FROM agent_requests WHERE tenant_id = %s"
                               " AND principal_id = %s AND request_key = %s",
                               (actor.tenant_id, actor.principal_id, key)).fetchone()
        return row["document"], row["request_hash"]

    def load(self, actor, request_id: str) -> dict | None:
        with self._tx(self.pool, actor.tenant_id) as conn:
            row = conn.execute("SELECT document FROM agent_requests WHERE tenant_id = %s AND principal_id = %s"
                               " AND id = %s AND customer_id IS NOT DISTINCT FROM %s",
                               (actor.tenant_id, actor.principal_id, request_id, actor.customer_id)).fetchone()
        return row["document"] if row else None

    def save(self, actor, doc: dict) -> None:
        with self._tx(self.pool, actor.tenant_id) as conn:
            self._update(conn, actor, doc, doc["updated_at"])

    def continuation(self, actor, request_id: str, key: str) -> tuple[str, int] | None:
        with self._tx(self.pool, actor.tenant_id) as conn:
            row = conn.execute("SELECT request_hash, revision FROM agent_continuations WHERE tenant_id = %s"
                               " AND principal_id = %s AND request_id = %s AND continuation_key = %s",
                               (actor.tenant_id, actor.principal_id, request_id, key)).fetchone()
        return (row["request_hash"], row["revision"]) if row else None

    def apply_continuation(self, actor, doc: dict, key: str, request_hash: str, now: str):
        """Record the continuation key and the new revision in one transaction."""
        with self._tx(self.pool, actor.tenant_id) as conn:
            conn.execute("INSERT INTO agent_continuations (tenant_id, principal_id, request_id, continuation_key,"
                         " request_hash, revision, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                         (actor.tenant_id, actor.principal_id, doc["id"], key, request_hash, doc["revision"],
                          datetime.fromisoformat(now)))
            self._update(conn, actor, doc, now)

    @staticmethod
    def _update(conn, actor, doc, now):
        conn.execute("UPDATE agent_requests SET document = %s, updated_at = %s WHERE tenant_id = %s"
                     " AND principal_id = %s AND id = %s",
                     (Jsonb(doc), datetime.fromisoformat(now), actor.tenant_id, actor.principal_id, doc["id"]))
