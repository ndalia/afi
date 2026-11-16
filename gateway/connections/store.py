"""Connection, check-run and lab-run records in the gateway's local SQLite store.

Documents are JSON so the record can grow. Every read is keyed by tenant: another tenant's id is
indistinguishable from a missing one. In PostgreSQL mode ``gateway.connections.postgres`` (migration 0012)
implements the same interface.
"""
from contextlib import contextmanager
import json
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS connection_records (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, revision INTEGER NOT NULL,
  doc TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS connection_records_tenant ON connection_records(tenant_id, created_at);
CREATE TABLE IF NOT EXISTS connection_check_runs (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, connection_id TEXT NOT NULL,
  doc TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS connection_check_runs_conn ON connection_check_runs(tenant_id, connection_id, created_at);
CREATE TABLE IF NOT EXISTS connection_events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT NOT NULL, connection_id TEXT NOT NULL,
  type TEXT NOT NULL, actor_id TEXT NOT NULL, revision INTEGER NOT NULL, data TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lab_runs (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, actor_id TEXT NOT NULL, idempotency_key TEXT NOT NULL,
  request_hash TEXT NOT NULL, connection_id TEXT NOT NULL, doc TEXT NOT NULL, created_at TEXT NOT NULL,
  UNIQUE (tenant_id, actor_id, idempotency_key));
CREATE INDEX IF NOT EXISTS lab_runs_conn ON lab_runs(tenant_id, connection_id, created_at);
"""


class ConnectionStore:
    def __init__(self, store):
        """``store`` is the gateway ``Store``; its lock and transactions are shared."""
        self._store = store
        with store._lock:
            store.conn.executescript(SCHEMA)

    def tx(self, tenant_id: str | None = None):
        return self._store.tx()

    @contextmanager
    def read(self, tenant_id: str | None = None):
        with self._store._lock:
            yield self._store.conn

    @staticmethod
    def _doc(row) -> dict | None:
        return json.loads(row["doc"]) if row else None

    def connection(self, conn: sqlite3.Connection, tenant_id: str, connection_id: str) -> dict | None:
        return self._doc(conn.execute("SELECT doc FROM connection_records WHERE tenant_id=? AND id=?",
                                      (tenant_id, connection_id)).fetchone())

    def connections(self, conn, tenant_id: str) -> list[dict]:
        return [json.loads(r["doc"]) for r in conn.execute(
            "SELECT doc FROM connection_records WHERE tenant_id=? ORDER BY created_at, id", (tenant_id,))]

    def insert_connection(self, conn, doc: dict) -> None:
        conn.execute("INSERT INTO connection_records VALUES (?,?,?,?,?,?)",
                     (doc["id"], doc["tenant_id"], doc["revision"], json.dumps(doc), doc["created_at"],
                      doc["updated_at"]))

    def save_connection(self, conn, doc: dict) -> None:
        conn.execute("UPDATE connection_records SET revision=?, doc=?, updated_at=? WHERE tenant_id=? AND id=?",
                     (doc["revision"], json.dumps(doc), doc["updated_at"], doc["tenant_id"], doc["id"]))

    def event(self, conn, doc: dict, type_: str, actor_id: str, data: dict, now: str) -> None:
        conn.execute("INSERT INTO connection_events (tenant_id, connection_id, type, actor_id, revision, data, created_at)"
                     " VALUES (?,?,?,?,?,?,?)",
                     (doc["tenant_id"], doc["id"], type_, actor_id, doc["revision"], json.dumps(data), now))

    def events(self, conn, tenant_id: str, connection_id: str) -> list[dict]:
        return [{"type": r["type"], "actor_id": r["actor_id"], "revision": r["revision"],
                 "data": json.loads(r["data"]), "at": r["created_at"]}
                for r in conn.execute("SELECT * FROM connection_events WHERE tenant_id=? AND connection_id=?"
                                      " ORDER BY seq", (tenant_id, connection_id))]

    def insert_check_run(self, conn, run: dict) -> None:
        conn.execute("INSERT INTO connection_check_runs VALUES (?,?,?,?,?)",
                     (run["id"], run["tenant_id"], run["connection_id"], json.dumps(run), run["started_at"]))

    def check_run(self, conn, tenant_id: str, connection_id: str, run_id: str) -> dict | None:
        return self._doc(conn.execute(
            "SELECT doc FROM connection_check_runs WHERE tenant_id=? AND connection_id=? AND id=?",
            (tenant_id, connection_id, run_id)).fetchone())

    def check_runs(self, conn, tenant_id: str, connection_id: str) -> list[dict]:
        return [json.loads(r["doc"]) for r in conn.execute(
            "SELECT doc FROM connection_check_runs WHERE tenant_id=? AND connection_id=? ORDER BY created_at, id",
            (tenant_id, connection_id))]

    def lab_run_by_key(self, conn, tenant_id: str, actor_id: str, key: str) -> tuple[str, dict] | None:
        row = conn.execute("SELECT request_hash, doc FROM lab_runs WHERE tenant_id=? AND actor_id=? AND idempotency_key=?",
                           (tenant_id, actor_id, key)).fetchone()
        return (row["request_hash"], json.loads(row["doc"])) if row else None

    def lab_run(self, conn, tenant_id: str, run_id: str) -> dict | None:
        return self._doc(conn.execute("SELECT doc FROM lab_runs WHERE tenant_id=? AND id=?",
                                      (tenant_id, run_id)).fetchone())

    def lab_runs(self, conn, tenant_id: str, connection_id: str) -> list[dict]:
        return [json.loads(r["doc"]) for r in conn.execute(
            "SELECT doc FROM lab_runs WHERE tenant_id=? AND connection_id=? ORDER BY created_at, id",
            (tenant_id, connection_id))]

    def insert_lab_run(self, conn, run: dict, key: str, request_hash: str) -> None:
        conn.execute("INSERT INTO lab_runs VALUES (?,?,?,?,?,?,?,?)",
                     (run["id"], run["tenant_id"], run["actor_id"], key, request_hash, run["connection_id"],
                      json.dumps(run), run["created_at"]))

    def save_lab_run(self, conn, run: dict) -> None:
        conn.execute("UPDATE lab_runs SET doc=? WHERE tenant_id=? AND id=?",
                     (json.dumps(run), run["tenant_id"], run["id"]))
