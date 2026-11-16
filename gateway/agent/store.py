"""Tenant-scoped SQLite storage for company-agent requests.

Lives beside the core schema in the same file but is owned here. PostgreSQL mode uses
``gateway.agent.postgres`` (migration 0010) instead. Every query filters by tenant and principal.
"""
from contextlib import nullcontext
import json

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_requests (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, principal_id TEXT NOT NULL, customer_id TEXT,
  request_key TEXT NOT NULL, request_hash TEXT NOT NULL, document TEXT NOT NULL,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE (tenant_id, principal_id, request_key));
CREATE TABLE IF NOT EXISTS agent_continuations (
  tenant_id TEXT NOT NULL, principal_id TEXT NOT NULL, request_id TEXT NOT NULL REFERENCES agent_requests(id),
  continuation_key TEXT NOT NULL, request_hash TEXT NOT NULL, revision INTEGER NOT NULL, created_at TEXT NOT NULL,
  PRIMARY KEY (tenant_id, principal_id, request_id, continuation_key));
"""


class AgentStore:
    def __init__(self, store):
        self.store = store
        with store.tx() as conn:
            for statement in filter(str.strip, SCHEMA.split(";")):
                conn.execute(statement)

    def request_lock(self, actor, request_id: str):
        """One process owns the SQLite file; the service's in-process lock already serializes a request."""
        return nullcontext()

    def insert(self, actor, key: str, request_hash: str, doc: dict) -> tuple[dict, str] | None:
        """Insert a new request, or return the existing (document, hash) for this key."""
        with self.store.tx() as conn:
            row = conn.execute("SELECT document, request_hash FROM agent_requests WHERE tenant_id=? AND "
                               "principal_id=? AND request_key=?", (actor.tenant_id, actor.principal_id, key)).fetchone()
            if row:
                return json.loads(row["document"]), row["request_hash"]
            conn.execute("INSERT INTO agent_requests VALUES (?,?,?,?,?,?,?,?,?)",
                         (doc["id"], actor.tenant_id, actor.principal_id, actor.customer_id, key, request_hash,
                          json.dumps(doc), doc["created_at"], doc["updated_at"]))
        return None

    def load(self, actor, request_id: str) -> dict | None:
        with self.store.tx() as conn:
            row = conn.execute("SELECT document FROM agent_requests WHERE tenant_id=? AND principal_id=? AND id=? "
                               "AND customer_id IS ?", (actor.tenant_id, actor.principal_id, request_id,
                                                        actor.customer_id)).fetchone()
        return json.loads(row["document"]) if row else None

    def save(self, actor, doc: dict) -> None:
        with self.store.tx() as conn:
            conn.execute("UPDATE agent_requests SET document=?, updated_at=? WHERE tenant_id=? AND principal_id=? "
                         "AND id=?", (json.dumps(doc), doc["updated_at"], actor.tenant_id, actor.principal_id, doc["id"]))

    def continuation(self, actor, request_id: str, key: str) -> tuple[str, int] | None:
        with self.store.tx() as conn:
            row = conn.execute("SELECT request_hash, revision FROM agent_continuations WHERE tenant_id=? AND "
                               "principal_id=? AND request_id=? AND continuation_key=?",
                               (actor.tenant_id, actor.principal_id, request_id, key)).fetchone()
        return (row["request_hash"], row["revision"]) if row else None

    def apply_continuation(self, actor, doc: dict, key: str, request_hash: str, now: str):
        """Record the continuation key and the new revision in one transaction."""
        with self.store.tx() as conn:
            conn.execute("INSERT INTO agent_continuations VALUES (?,?,?,?,?,?,?)",
                         (actor.tenant_id, actor.principal_id, doc["id"], key, request_hash, doc["revision"], now))
            conn.execute("UPDATE agent_requests SET document=?, updated_at=? WHERE tenant_id=? AND principal_id=? "
                         "AND id=?", (json.dumps(doc), now, actor.tenant_id, actor.principal_id, doc["id"]))
