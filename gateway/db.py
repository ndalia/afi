"""SQLite persistence for a single-process local demo, including authoritative mock commerce data."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import sqlite3
import threading


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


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
 type TEXT NOT NULL, created_at TEXT NOT NULL, data TEXT NOT NULL,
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
        policy = canonical({"version": 1, "return_window_days": 30, "return_fee_cents": 0,
                            "require_return_approval": True})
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
