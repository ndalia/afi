"""PostgreSQL storage for connection records, check runs, events and lab runs (migration 0012).

The same interface as ``ConnectionStore``. Runs as the application role under row-level security: every
transaction sets ``app.tenant_id`` and every query also filters by tenant. It has its own small pool because
the connector overlay reads connections while an engine transaction may hold a connection from the engine pool.
"""
from contextlib import contextmanager
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

from gateway.persistence.ledger import create_pool

POOL_SIZE = 8


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


class PostgresConnectionStore:
    def __init__(self, pool):
        self.pool = create_pool(pool.conninfo, max_size=POOL_SIZE)

    def close(self):
        self.pool.close()

    @contextmanager
    def read(self, tenant_id: str):
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
            yield conn

    @contextmanager
    def tx(self, tenant_id: str):
        """Writes for one tenant are serialized, as the SQLite store's lock does: a revision check, a publish
        that must be the only binding of a capability, and a lab idempotency check each see committed state."""
        with self.read(tenant_id) as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"afi.connections:{tenant_id}",))
            yield conn

    @staticmethod
    def _docs(rows) -> list[dict]:
        return [r["document"] for r in rows]

    def connection(self, conn, tenant_id: str, connection_id: str) -> dict | None:
        row = conn.execute("SELECT document FROM connection_records WHERE tenant_id = %s AND id = %s",
                           (tenant_id, connection_id)).fetchone()
        return row["document"] if row else None

    def connections(self, conn, tenant_id: str) -> list[dict]:
        return self._docs(conn.execute("SELECT document FROM connection_records WHERE tenant_id = %s"
                                       " ORDER BY created_at, id", (tenant_id,)))

    def insert_connection(self, conn, doc: dict) -> None:
        conn.execute("INSERT INTO connection_records (tenant_id, id, revision, document, created_at, updated_at)"
                     " VALUES (%s, %s, %s, %s, %s, %s)",
                     (doc["tenant_id"], doc["id"], doc["revision"], Jsonb(doc),
                      datetime.fromisoformat(doc["created_at"]), datetime.fromisoformat(doc["updated_at"])))

    def save_connection(self, conn, doc: dict) -> None:
        conn.execute("UPDATE connection_records SET revision = %s, document = %s, updated_at = %s"
                     " WHERE tenant_id = %s AND id = %s",
                     (doc["revision"], Jsonb(doc), datetime.fromisoformat(doc["updated_at"]), doc["tenant_id"],
                      doc["id"]))

    def event(self, conn, doc: dict, type_: str, actor_id: str, data: dict, now: str) -> None:
        conn.execute("INSERT INTO connection_events (tenant_id, connection_id, type, actor_id, revision, data,"
                     " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                     (doc["tenant_id"], doc["id"], type_, actor_id, doc["revision"], Jsonb(data),
                      datetime.fromisoformat(now)))

    def events(self, conn, tenant_id: str, connection_id: str) -> list[dict]:
        return [{"type": r["type"], "actor_id": r["actor_id"], "revision": r["revision"], "data": r["data"],
                 "at": _iso(r["created_at"])}
                for r in conn.execute("SELECT type, actor_id, revision, data, created_at FROM connection_events"
                                      " WHERE tenant_id = %s AND connection_id = %s ORDER BY seq",
                                      (tenant_id, connection_id))]

    def insert_check_run(self, conn, run: dict) -> None:
        conn.execute("INSERT INTO connection_check_runs (tenant_id, id, connection_id, document, created_at)"
                     " VALUES (%s, %s, %s, %s, %s)",
                     (run["tenant_id"], run["id"], run["connection_id"], Jsonb(run),
                      datetime.fromisoformat(run["started_at"])))

    def check_run(self, conn, tenant_id: str, connection_id: str, run_id: str) -> dict | None:
        row = conn.execute("SELECT document FROM connection_check_runs WHERE tenant_id = %s AND connection_id = %s"
                           " AND id = %s", (tenant_id, connection_id, run_id)).fetchone()
        return row["document"] if row else None

    def check_runs(self, conn, tenant_id: str, connection_id: str) -> list[dict]:
        return self._docs(conn.execute("SELECT document FROM connection_check_runs WHERE tenant_id = %s"
                                       " AND connection_id = %s ORDER BY created_at, id", (tenant_id, connection_id)))

    def lab_run_by_key(self, conn, tenant_id: str, actor_id: str, key: str) -> tuple[str, dict] | None:
        row = conn.execute("SELECT request_hash, document FROM lab_runs WHERE tenant_id = %s AND actor_id = %s"
                           " AND idempotency_key = %s", (tenant_id, actor_id, key)).fetchone()
        return (row["request_hash"], row["document"]) if row else None

    def lab_run(self, conn, tenant_id: str, run_id: str) -> dict | None:
        row = conn.execute("SELECT document FROM lab_runs WHERE tenant_id = %s AND id = %s",
                           (tenant_id, run_id)).fetchone()
        return row["document"] if row else None

    def lab_runs(self, conn, tenant_id: str, connection_id: str) -> list[dict]:
        return self._docs(conn.execute("SELECT document FROM lab_runs WHERE tenant_id = %s AND connection_id = %s"
                                       " ORDER BY created_at, id", (tenant_id, connection_id)))

    def insert_lab_run(self, conn, run: dict, key: str, request_hash: str) -> None:
        conn.execute(
            "INSERT INTO lab_runs (tenant_id, id, actor_id, idempotency_key, request_hash, connection_id, document,"
            " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (run["tenant_id"], run["id"], run["actor_id"], key, request_hash, run["connection_id"], Jsonb(run),
             datetime.fromisoformat(run["created_at"])))
