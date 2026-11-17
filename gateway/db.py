"""SQLite persistence for a single-process local demo, including authoritative mock commerce data."""
from contextlib import AbstractContextManager, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import sqlite3
import threading
from typing import Protocol

from .analytics import ANALYTICS_EVENTS
from .workflows.lifecycle import TERMINAL


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


DEFAULT_POLICY = {"version": 1, "return_window_days": 30, "return_fee_cents": 0,
                  "require_return_approval": True}

SCHEMA = """
CREATE TABLE IF NOT EXISTS tenants (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, policy TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS products (
 tenant_id TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL, description TEXT NOT NULL,
 price_cents INTEGER NOT NULL, currency TEXT NOT NULL, inventory INTEGER NOT NULL,
 PRIMARY KEY (tenant_id, id)
);
CREATE TABLE IF NOT EXISTS orders (
 tenant_id TEXT NOT NULL, id TEXT NOT NULL, customer_id TEXT NOT NULL, status TEXT NOT NULL,
 delivered_at TEXT, total_cents INTEGER NOT NULL, currency TEXT NOT NULL,
 carrier TEXT NOT NULL, tracking_number TEXT NOT NULL, return_mode TEXT NOT NULL DEFAULT 'normal',
 PRIMARY KEY (tenant_id,id)
);
CREATE TABLE IF NOT EXISTS intents (
 id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, principal_id TEXT NOT NULL, customer_id TEXT,
 idempotency_key TEXT NOT NULL, request_hash TEXT NOT NULL, capability TEXT NOT NULL,
 status TEXT NOT NULL, document TEXT NOT NULL, created_at TEXT NOT NULL,
 UNIQUE (tenant_id,principal_id,idempotency_key)
);
CREATE TABLE IF NOT EXISTS events (
 id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT NOT NULL, intent_id TEXT NOT NULL,
 type TEXT NOT NULL, created_at TEXT NOT NULL, data TEXT NOT NULL, request_id TEXT,
 FOREIGN KEY (intent_id) REFERENCES intents(id)
);
CREATE INDEX IF NOT EXISTS events_intent ON events(tenant_id,intent_id,id);
CREATE TABLE IF NOT EXISTS operations (
 id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, intent_id TEXT NOT NULL UNIQUE,
 connector_key TEXT NOT NULL UNIQUE, state TEXT NOT NULL, request TEXT NOT NULL,
 provider_ref TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS returns (
 id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, order_id TEXT NOT NULL, customer_id TEXT NOT NULL,
 connector_key TEXT NOT NULL UNIQUE, reason TEXT NOT NULL, fee_cents INTEGER NOT NULL,
 status TEXT NOT NULL, created_at TEXT NOT NULL,
 UNIQUE (tenant_id,order_id)
);
CREATE TABLE IF NOT EXISTS read_cache (
 key TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, data TEXT NOT NULL, expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS write_controls (
 tenant_id TEXT PRIMARY KEY, writes_enabled INTEGER NOT NULL, updated_by TEXT NOT NULL, updated_at TEXT NOT NULL
);
"""


class Store:
    def __init__(self, path: str):
        self.path = path
        if path != ":memory:":
            Path(path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=10)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA journal_mode=WAL")
        self._lock = threading.RLock()
        with self._lock:
            self.conn.executescript(SCHEMA)
            if "request_id" not in {row["name"] for row in self.conn.execute("PRAGMA table_info(events)")}:
                self.conn.execute("ALTER TABLE events ADD COLUMN request_id TEXT")
            self.seed()

    @contextmanager
    def tx(self):
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
                self.conn.execute("COMMIT")
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise

    def close(self):
        with self._lock:
            self.conn.close()

    def seed(self):
        now = datetime.now(timezone.utc)
        policy = canonical(DEFAULT_POLICY)
        with self.tx() as conn:
            for tenant, name in [("maison_demo", "Maison Demo"), ("other_demo", "Other Demo")]:
                conn.execute("INSERT OR IGNORE INTO tenants VALUES (?,?,?)", (tenant, name, policy))
            products = [
                ("p_serum", "Renewal Serum", "Lightweight daily skincare serum", 6800, 24),
                ("p_cleanser", "Gentle Cleanser", "A fragrance-free daily cleanser", 3200, 48),
                ("p_cream", "Barrier Cream", "A rich moisturizer for dry skin", 5400, 18),
            ]
            for tenant in ("maison_demo", "other_demo"):
                for pid, name, description, price, inventory in products:
                    conn.execute("INSERT OR IGNORE INTO products VALUES (?,?,?,?,?,?,?)",
                                 (tenant, pid, name, description, price, "USD", inventory))
            fixtures = [
                ("maison_demo", "ord_1001", "cus_alice", 5, "normal"),
                ("maison_demo", "ord_1002", "cus_alice", 45, "normal"),
                ("maison_demo", "ord_1003", "cus_bob", 5, "normal"),
                ("maison_demo", "ord_1004", "cus_alice", 3, "timeout_after_write"),
                ("other_demo", "ord_2001", "cus_bob", 4, "normal"),
            ]
            for tenant, oid, cid, days, mode in fixtures:
                conn.execute("INSERT OR IGNORE INTO orders VALUES (?,?,?,?,?,?,?,?,?,?)", (
                    tenant, oid, cid, "delivered", (now - timedelta(days=days)).isoformat(),
                    6800, "USD", "Demo Parcel", "DEMO-" + oid, mode))


class EngineTx(Protocol):
    """One engine transaction: the reads and writes `Engine` makes, all scoped to the tenant passed in."""

    def tenant(self, tenant_id: str) -> dict: ...
    def policy(self, tenant_id: str, lock: bool = False) -> dict: ...
    def versions_registered(self, workflow_version: str, connector_version: str) -> bool: ...
    def publish_policy(self, tenant_id: str, policy: dict, expected_version: int, published_by: str) -> None: ...
    def invalidate_cache(self, tenant_id: str) -> None: ...
    def write_control(self, tenant_id: str, lock: bool = False) -> dict | None: ...
    def set_write_control(self, tenant_id: str, writes_enabled: bool, updated_by: str) -> None: ...
    def cached_read(self, tenant_id: str, key: str, now_epoch: float) -> dict | None: ...
    def cache_read(self, tenant_id: str, key: str, data: dict, expires_at: float) -> None: ...
    def append_event(self, tenant_id: str, intent_id: str, kind: str, data: dict,
                     request_id: str | None = None) -> None: ...
    def events(self, tenant_id: str, intent_id: str) -> list[dict]: ...
    def intent(self, tenant_id: str, intent_id: str, lock: bool | str = False) -> dict | None: ...
    def intent_by_key(self, tenant_id: str, principal_id: str, idempotency_key: str) -> dict | None: ...
    def recent_intents(self, tenant_id: str, limit: int) -> list[dict]: ...
    def insert_intent(self, doc: dict, idempotency_key: str, request_hash: str) -> None: ...
    def save_intent(self, doc: dict) -> None: ...
    def insert_operation(self, operation: dict, intent_id: str, now: str) -> None: ...
    def intent_operation(self, tenant_id: str, intent_id: str) -> dict: ...
    def operation_state(self, tenant_id: str, intent_id: str) -> tuple[str, str | None] | None: ...
    def set_operation_state(self, tenant_id: str, operation_id: str, state: str,
                            provider_ref: str | None = None) -> None: ...
    def unresolved_operation(self, tenant_id: str, order_id: str, prepared_before: str | None = None) -> bool: ...
    def metrics(self, tenant_id: str) -> dict: ...
    def analytics_rows(self, tenant_id: str, since: str, limit: int) -> dict: ...


class EngineStore(Protocol):
    # True when only the durable outbox worker dispatches prepared operations, never the engine inline.
    queues_dispatch: bool

    def tx(self) -> AbstractContextManager[EngineTx]: ...


class SqliteEngineStore:
    """The demo `EngineStore`: the engine's transactions on the local SQLite `Store`."""

    queues_dispatch = False

    def __init__(self, store: Store):
        self.store = store

    @contextmanager
    def tx(self):
        with self.store.tx() as conn:
            yield SqliteEngineTx(conn)


def _intent_row(row) -> dict | None:
    if row is None:
        return None
    return {"id": row["id"], "principal_id": row["principal_id"], "customer_id": row["customer_id"],
            "request_hash": row["request_hash"], "document": json.loads(row["document"])}


class SqliteEngineTx:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def tenant(self, tenant_id):
        row = self.conn.execute("SELECT * FROM tenants WHERE id=?", (tenant_id,)).fetchone()
        return {"id": row["id"], "name": row["name"], "policy": json.loads(row["policy"])}

    def policy(self, tenant_id, lock=False):
        # BEGIN IMMEDIATE already serializes every transaction, so `lock` needs nothing more here.
        return json.loads(self.conn.execute("SELECT policy FROM tenants WHERE id=?", (tenant_id,)).fetchone()[0])

    def versions_registered(self, workflow_version, connector_version):
        # The demo dispatches inline and keeps no version registry.
        return True

    def publish_policy(self, tenant_id, policy, expected_version, published_by):
        self.conn.execute("UPDATE tenants SET policy=? WHERE id=?", (canonical(policy), tenant_id))
        self.invalidate_cache(tenant_id)

    def invalidate_cache(self, tenant_id):
        self.conn.execute("DELETE FROM read_cache WHERE tenant_id=?", (tenant_id,))

    def write_control(self, tenant_id, lock=False):
        row = self.conn.execute("SELECT writes_enabled, updated_by, updated_at FROM write_controls WHERE tenant_id=?",
                                (tenant_id,)).fetchone()
        if row is None:
            return None
        return {"writes_enabled": bool(row["writes_enabled"]), "updated_by": row["updated_by"],
                "updated_at": row["updated_at"]}

    def set_write_control(self, tenant_id, writes_enabled, updated_by):
        self.conn.execute("""INSERT INTO write_controls VALUES (?,?,?,?) ON CONFLICT (tenant_id) DO UPDATE SET
                             writes_enabled=excluded.writes_enabled, updated_by=excluded.updated_by,
                             updated_at=excluded.updated_at""", (tenant_id, int(writes_enabled), updated_by, utcnow()))

    def cached_read(self, tenant_id, key, now_epoch):
        self.conn.execute("DELETE FROM read_cache WHERE expires_at<=?", (now_epoch,))
        hit = self.conn.execute("SELECT data FROM read_cache WHERE key=? AND tenant_id=? AND expires_at>?",
                                (key, tenant_id, now_epoch)).fetchone()
        return json.loads(hit[0]) if hit else None

    def cache_read(self, tenant_id, key, data, expires_at):
        self.conn.execute("INSERT OR REPLACE INTO read_cache VALUES (?,?,?,?)",
                          (key, tenant_id, canonical(data), expires_at))

    def append_event(self, tenant_id, intent_id, kind, data, request_id=None):
        self.conn.execute("INSERT INTO events(tenant_id,intent_id,type,created_at,data,request_id) VALUES (?,?,?,?,?,?)",
                          (tenant_id, intent_id, kind, utcnow(), canonical(data), request_id))

    def events(self, tenant_id, intent_id):
        rows = self.conn.execute("SELECT * FROM events WHERE tenant_id=? AND intent_id=? ORDER BY id",
                                 (tenant_id, intent_id)).fetchall()
        return [{"id": str(r["id"]), "type": r["type"], "created_at": r["created_at"],
                 "data": json.loads(r["data"]), "request_id": r["request_id"]} for r in rows]

    def intent(self, tenant_id, intent_id, lock=False):
        return _intent_row(self.conn.execute("SELECT * FROM intents WHERE id=? AND tenant_id=?",
                                             (intent_id, tenant_id)).fetchone())

    def intent_by_key(self, tenant_id, principal_id, idempotency_key):
        return _intent_row(self.conn.execute(
            "SELECT * FROM intents WHERE tenant_id=? AND principal_id=? AND idempotency_key=?",
            (tenant_id, principal_id, idempotency_key)).fetchone())

    def recent_intents(self, tenant_id, limit):
        rows = self.conn.execute("SELECT document FROM intents WHERE tenant_id=? ORDER BY created_at DESC LIMIT ?",
                                 (tenant_id, limit)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def insert_intent(self, doc, idempotency_key, request_hash):
        self.conn.execute("INSERT INTO intents VALUES (?,?,?,?,?,?,?,?,?,?)", (
            doc["id"], doc["tenant_id"], doc["principal_id"], doc["customer_id"], idempotency_key,
            request_hash, doc["capability"], doc["status"], canonical(doc), doc["created_at"]))

    def save_intent(self, doc):
        self.conn.execute("UPDATE intents SET status=?,document=? WHERE id=? AND tenant_id=?",
                          (doc["status"], canonical(doc), doc["id"], doc["tenant_id"]))

    def insert_operation(self, operation, intent_id, now):
        self.conn.execute("INSERT INTO operations VALUES (?,?,?,?,?,?,?,?,?)", (
            operation["id"], operation["tenant_id"], intent_id, operation["idempotency_key"], "prepared",
            canonical(operation), None, now, now))

    def intent_operation(self, tenant_id, intent_id):
        row = self.conn.execute("SELECT * FROM operations WHERE tenant_id=? AND intent_id=?",
                                (tenant_id, intent_id)).fetchone()
        return json.loads(row["request"])

    def operation_state(self, tenant_id, intent_id):
        row = self.conn.execute("SELECT state FROM operations WHERE tenant_id=? AND intent_id=?",
                                (tenant_id, intent_id)).fetchone()
        return (row["state"], None) if row else None

    def set_operation_state(self, tenant_id, operation_id, state, provider_ref=None):
        self.conn.execute("UPDATE operations SET state=?,provider_ref=coalesce(?,provider_ref),updated_at=? "
                          "WHERE id=? AND tenant_id=?", (state, provider_ref, utcnow(), operation_id, tenant_id))

    def unresolved_operation(self, tenant_id, order_id, prepared_before=None):
        """Whether an earlier operation on this order may still reach or have reached the provider."""
        query = ("SELECT 1 FROM operations WHERE tenant_id=? AND json_extract(request, '$.order_id')=?"
                 f" AND state NOT IN ({','.join('?' * len(TERMINAL))})")
        params = [tenant_id, order_id, *sorted(TERMINAL)]
        if prepared_before:
            query += " AND rowid < (SELECT rowid FROM operations WHERE id=?)"
            params.append(prepared_before)
        return self.conn.execute(query, params).fetchone() is not None

    def analytics_rows(self, tenant_id, since, limit):
        conn = self.conn
        intents = conn.execute(
            "SELECT i.id, i.principal_id, i.capability, i.status, i.created_at,"
            " json_extract(i.document, '$.error.code') AS error_code, o.state AS operation_state,"
            " NULL AS operation_error, o.updated_at AS operation_updated_at"
            " FROM intents i LEFT JOIN operations o ON o.tenant_id = i.tenant_id AND o.intent_id = i.id"
            " WHERE i.tenant_id=? AND i.created_at>=? ORDER BY i.created_at DESC LIMIT ?",
            (tenant_id, since, limit)).fetchall()
        ids = [r["id"] for r in intents]
        events = []
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            events += conn.execute(
                f"SELECT intent_id, type, created_at, json_extract(data, '$.started_at') AS started_at FROM events WHERE tenant_id=? AND intent_id IN ({','.join('?' * len(chunk))})"
                f" AND type IN ({','.join('?' * len(ANALYTICS_EVENTS))})", (tenant_id, *chunk, *ANALYTICS_EVENTS)).fetchall()
        operations = conn.execute("SELECT state, created_at FROM operations WHERE tenant_id=?", (tenant_id,)).fetchall()
        return {"intents": [dict(r) for r in intents], "events": [dict(r) for r in events],
                "operations": [dict(r) for r in operations]}

    def metrics(self, tenant_id):
        conn = self.conn
        return {
            "by_status": dict(conn.execute("SELECT status,COUNT(*) FROM intents WHERE tenant_id=? GROUP BY status", (tenant_id,)).fetchall()),
            "by_capability": dict(conn.execute("SELECT capability,COUNT(*) FROM intents WHERE tenant_id=? GROUP BY capability", (tenant_id,)).fetchall()),
            "cache_events": dict(conn.execute("SELECT type,COUNT(*) FROM events WHERE tenant_id=? AND type IN ('cache.hit','cache.miss') GROUP BY type", (tenant_id,)).fetchall()),
            "operation_states": dict(conn.execute("SELECT state,COUNT(*) FROM operations WHERE tenant_id=? GROUP BY state", (tenant_id,)).fetchall()),
        }
