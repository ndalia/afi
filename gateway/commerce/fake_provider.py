"""An independently runnable fake commerce provider for connector and recovery tests.

It runs in its own process with its own SQLite file, so a committed effect here
cannot be rolled back by any gateway transaction. Faults are injected through
an admin endpoint. It is a local test double: its idempotency and lookup
semantics are what this file implements, not evidence of any real provider's.

    python -m gateway.commerce.fake_provider --port 8100 --db data/fake-provider.db \
        --tenant-token maison_demo=fake-maison-token --admin-token fake-admin-token
"""
import argparse
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import threading
import time
from typing import Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from ..db import Store, utcnow

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
 tenant_id TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL, description TEXT NOT NULL,
 price_cents INTEGER NOT NULL, currency TEXT NOT NULL, inventory INTEGER NOT NULL, PRIMARY KEY (tenant_id, id)
);
CREATE TABLE IF NOT EXISTS orders (
 tenant_id TEXT NOT NULL, id TEXT NOT NULL, customer_id TEXT NOT NULL, status TEXT NOT NULL, delivered_at TEXT,
 total_cents INTEGER NOT NULL, currency TEXT NOT NULL, carrier TEXT NOT NULL, tracking_number TEXT NOT NULL,
 PRIMARY KEY (tenant_id, id)
);
CREATE TABLE IF NOT EXISTS returns (
 id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, operation_key TEXT NOT NULL, order_id TEXT NOT NULL,
 customer_id TEXT NOT NULL, reason TEXT NOT NULL, fee_cents INTEGER NOT NULL, currency TEXT NOT NULL,
 status TEXT NOT NULL, created_at TEXT NOT NULL,
 UNIQUE (tenant_id, operation_key), UNIQUE (tenant_id, order_id)
);
"""

Operation = Literal["search_products", "get_order", "order_evidence", "create_return", "find_return"]
Mode = Literal["commit_then_timeout", "timeout", "conflict", "malformed", "foreign_record", "unavailable", "stale"]


class Fault(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: Operation
    mode: Mode
    times: int = Field(default=1, ge=1, le=100)
    delay_seconds: float = Field(default=1.0, ge=0, le=30)


class ReturnBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    customer_id: str = Field(min_length=1)
    order_id: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    fee_cents: int = Field(ge=0)
    currency: str


class ProviderDB:
    def __init__(self, path: str):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=10)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self._lock = threading.RLock()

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

    def seed_demo_fixture(self):
        """Copy the gateway's demo catalog and orders so both sides describe the same company."""
        fixture = Store(":memory:")
        try:
            products = fixture.conn.execute("SELECT * FROM products").fetchall()
            orders = fixture.conn.execute("SELECT * FROM orders").fetchall()
        finally:
            fixture.close()
        with self.tx() as conn:
            for p in products:
                conn.execute("INSERT OR IGNORE INTO products VALUES (?,?,?,?,?,?,?)",
                             tuple(p[k] for k in ("tenant_id", "id", "name", "description", "price_cents",
                                                  "currency", "inventory")))
            for o in orders:
                conn.execute("INSERT OR IGNORE INTO orders VALUES (?,?,?,?,?,?,?,?,?)",
                             tuple(o[k] for k in ("tenant_id", "id", "customer_id", "status", "delivered_at",
                                                  "total_cents", "currency", "carrier", "tracking_number")))


class Faults:
    def __init__(self):
        self._queued: list[Fault] = []
        self._lock = threading.Lock()

    def add(self, fault: Fault):
        with self._lock:
            self._queued.append(fault)

    def clear(self):
        with self._lock:
            self._queued.clear()

    def take(self, operation: str) -> Fault | None:
        with self._lock:
            for index, fault in enumerate(self._queued):
                if fault.operation == operation:
                    if fault.times == 1:
                        self._queued.pop(index)
                    else:
                        self._queued[index] = fault.model_copy(update={"times": fault.times - 1})
                    return fault
        return None


def _return_json(row) -> dict:
    return {"return_id": row["id"], "order_id": row["order_id"], "customer_id": row["customer_id"],
            "status": row["status"], "operation_key": row["operation_key"], "fee_cents": row["fee_cents"],
            "currency": row["currency"], "created_at": row["created_at"],
            "label": "FAKE PROVIDER — no shipping label or refund has been issued"}


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse({"code": code}, status_code=status)


def create_provider_app(db_path: str, tenant_tokens: dict[str, str], admin_token: str) -> FastAPI:
    db = ProviderDB(db_path)
    db.seed_demo_fixture()
    faults = Faults()
    calls = {name: 0 for name in ("search_products", "get_order", "order_evidence", "create_return", "find_return")}
    calls_lock = threading.Lock()
    tenants_by_token = {token: tenant for tenant, token in tenant_tokens.items()}
    app = FastAPI(title="Fake commerce provider (local test double)")

    def tenant(authorization: str = Header(default="")) -> str:
        token = authorization.removeprefix("Bearer ")
        if token not in tenants_by_token:
            raise HTTPException(401, "unknown provider token")
        return tenants_by_token[token]

    def admin(authorization: str = Header(default="")):
        if authorization != f"Bearer {admin_token}":
            raise HTTPException(401, "admin token required")

    def injected(operation: str):
        """Faults that replace the response entirely; others are handled by the endpoint."""
        with calls_lock:
            calls[operation] += 1
        fault = faults.take(operation)
        if fault and fault.mode == "timeout":
            time.sleep(fault.delay_seconds)
            return fault, _error(504, "upstream_timeout")
        if fault and fault.mode == "unavailable":
            return fault, _error(503, "temporarily_unavailable")
        if fault and fault.mode == "malformed":
            return fault, JSONResponse({"unexpected": "shape", "status": "created"})
        return fault, None

    @app.get("/v1/products")
    def products(query: str = "", max_price_cents: int | None = Query(default=None, ge=0),
                 tenant_id: str = Depends(tenant)):
        fault, response = injected("search_products")
        if response:
            return response
        with db.tx() as conn:
            rows = conn.execute("SELECT * FROM products WHERE tenant_id=? ORDER BY price_cents", (tenant_id,)).fetchall()
        return [dict(r) | {"provider_sku": "SKU-" + r["id"]} for r in rows
                if query.lower() in (r["name"] + " " + r["description"]).lower()
                and (max_price_cents is None or r["price_cents"] <= max_price_cents)]

    def order_row(conn, tenant_id, customer_id, order_id, fault):
        if fault and fault.mode == "foreign_record":
            return conn.execute("SELECT * FROM orders WHERE tenant_id=? AND id=?", (tenant_id, order_id)).fetchone()
        return conn.execute("SELECT * FROM orders WHERE tenant_id=? AND id=? AND customer_id=?",
                            (tenant_id, order_id, customer_id)).fetchone()

    @app.get("/v1/customers/{customer_id}/orders/{order_id}")
    def order(customer_id: str, order_id: str, tenant_id: str = Depends(tenant)):
        fault, response = injected("get_order")
        if response:
            return response
        with db.tx() as conn:
            row = order_row(conn, tenant_id, customer_id, order_id, fault)
        if not row:
            return _error(404, "not_found")
        return {k: row[k] for k in row.keys() if k != "tenant_id"} | {"internal_margin_cents": 2100}

    @app.get("/v1/customers/{customer_id}/orders/{order_id}/evidence")
    def evidence(customer_id: str, order_id: str, tenant_id: str = Depends(tenant)):
        fault, response = injected("order_evidence")
        if response:
            return response
        with db.tx() as conn:
            row = order_row(conn, tenant_id, customer_id, order_id, fault)
            if not row:
                return _error(404, "not_found")
            exists = conn.execute("SELECT 1 FROM returns WHERE tenant_id=? AND order_id=?",
                                  (tenant_id, order_id)).fetchone() is not None
        stale = bool(fault and fault.mode == "stale")
        return {"order_id": row["id"], "customer_id": row["customer_id"], "status": row["status"],
                "delivered_at": row["delivered_at"], "return_exists": exists and not stale,
                "as_of": utcnow(), "source": "fake-provider"}

    @app.post("/v1/returns")
    def create_return(body: ReturnBody, idempotency_key: str = Header(min_length=1, max_length=200),
                      tenant_id: str = Depends(tenant)):
        fault, response = injected("create_return")
        if response:
            return response
        if fault and fault.mode == "conflict":
            return _error(409, "provider_conflict")
        with db.tx() as conn:
            existing = conn.execute("SELECT * FROM returns WHERE tenant_id=? AND operation_key=?",
                                    (tenant_id, idempotency_key)).fetchone()
            if existing:
                same = all(existing[k] == getattr(body, k)
                           for k in ("customer_id", "order_id", "reason", "fee_cents", "currency"))
                if not same:
                    return _error(422, "idempotency_key_reused")
                return JSONResponse(_return_json(existing), headers={"Idempotent-Replayed": "true"})
            if not conn.execute("SELECT 1 FROM orders WHERE tenant_id=? AND id=? AND customer_id=?",
                                (tenant_id, body.order_id, body.customer_id)).fetchone():
                return _error(404, "order_not_found")
            if conn.execute("SELECT 1 FROM returns WHERE tenant_id=? AND order_id=?",
                            (tenant_id, body.order_id)).fetchone():
                return _error(409, "return_already_exists")
            rid = "fret_" + uuid4().hex
            conn.execute("INSERT INTO returns VALUES (?,?,?,?,?,?,?,?,?,?)", (
                rid, tenant_id, idempotency_key, body.order_id, body.customer_id, body.reason, body.fee_cents,
                body.currency, "created", utcnow()))
            row = conn.execute("SELECT * FROM returns WHERE id=?", (rid,)).fetchone()
        if fault and fault.mode == "commit_then_timeout":
            time.sleep(fault.delay_seconds)
            return _error(504, "upstream_timeout")
        return JSONResponse(_return_json(row), status_code=201)

    @app.get("/v1/returns/{operation_key}")
    def find_return(operation_key: str, tenant_id: str = Depends(tenant)):
        fault, response = injected("find_return")
        if response:
            return response
        with db.tx() as conn:
            if fault and fault.mode == "foreign_record":
                row = conn.execute("SELECT * FROM returns WHERE operation_key!=? ORDER BY created_at LIMIT 1",
                                   (operation_key,)).fetchone()
            else:
                row = conn.execute("SELECT * FROM returns WHERE tenant_id=? AND operation_key=?",
                                   (tenant_id, operation_key)).fetchone()
        if not row or (fault and fault.mode == "stale"):
            return _error(404, "not_found")
        return _return_json(row)

    @app.post("/_admin/faults", status_code=204, dependencies=[Depends(admin)])
    def add_fault(fault: Fault):
        faults.add(fault)

    @app.delete("/_admin/faults", status_code=204, dependencies=[Depends(admin)])
    def clear_faults():
        faults.clear()

    @app.get("/_admin/returns", dependencies=[Depends(admin)])
    def all_returns():
        with db.tx() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM returns ORDER BY created_at").fetchall()]

    @app.get("/_admin/stats", dependencies=[Depends(admin)])
    def operation_stats():
        with calls_lock:
            return {"calls": dict(calls)}

    @app.get("/_admin/snapshot", dependencies=[Depends(admin)])
    def business_snapshot(tenant_id: str | None = None):
        # The dashboard reads fixture records without contaminating connector call counts.
        with db.tx() as conn:
            result = {}
            for table in ("products", "orders", "returns"):
                query = f"SELECT * FROM {table}"
                params = ()
                if tenant_id is not None:
                    query += " WHERE tenant_id=?"
                    params = (tenant_id,)
                result[table] = [dict(row) for row in conn.execute(query + " ORDER BY id", params).fetchall()]
        result["stats"] = operation_stats()
        return result

    return app


def _tenant_tokens(values: list[str]) -> dict[str, str]:
    pairs = [value.split("=", 1) for value in values]
    if not pairs or any(len(pair) != 2 or not all(pair) for pair in pairs):
        raise SystemExit("--tenant-token must be given as tenant_id=token")
    return dict(pairs)


def main(argv=None):
    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument("--db", default="data/fake-provider.db")
    parser.add_argument("--tenant-token", action="append", default=[], help="tenant_id=token (repeatable)")
    parser.add_argument("--admin-token", required=True)
    args = parser.parse_args(argv)
    app = create_provider_app(args.db, _tenant_tokens(args.tenant_token), args.admin_token)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
