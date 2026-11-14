"""The connector boundary. DemoCommerce is an authoritative, local fake provider.

A real connector must provide equivalent idempotency and read-after-write lookup
semantics before it may be used for autonomous writes.
"""
from typing import Protocol
from uuid import uuid4
from .commerce.contract import AmbiguousOutcome, KnownRejection
from .db import Store, utcnow

# Legacy names for the contract's outcome classes.
AmbiguousWrite = AmbiguousOutcome
BusinessConflict = KnownRejection


class CommerceConnector(Protocol):
    provider: str

    def create_return(self, *, tenant_id: str, customer_id: str, order_id: str,
                      reason: str, fee_cents: int, idempotency_key: str) -> dict: ...

    def find_return(self, *, tenant_id: str, idempotency_key: str) -> dict | None: ...


class DemoCommerce:
    provider = "demo-commerce"

    def __init__(self, store: Store):
        self.store = store

    @staticmethod
    def resource(row) -> dict:
        return {"return_id": row["id"], "order_id": row["order_id"], "status": row["status"],
                "customer_id": row["customer_id"], "operation_key": row["connector_key"],
                "fee_cents": row["fee_cents"], "currency": "USD", "created_at": row["created_at"],
                "label": "DEMO ONLY — no shipping label or refund has been issued"}

    def create_return(self, *, tenant_id: str, customer_id: str, order_id: str,
                      reason: str, fee_cents: int, idempotency_key: str) -> dict:
        with self.store.tx() as conn:
            existing = conn.execute("SELECT * FROM returns WHERE tenant_id=? AND connector_key=?",
                                    (tenant_id, idempotency_key)).fetchone()
            if existing:
                expected = (customer_id, order_id, reason, fee_cents)
                actual = tuple(existing[k] for k in ("customer_id", "order_id", "reason", "fee_cents"))
                if actual != expected:
                    raise BusinessConflict("Provider idempotency payload mismatch")
                return self.resource(existing)
            order = conn.execute("SELECT * FROM orders WHERE tenant_id=? AND id=? AND customer_id=?",
                                 (tenant_id, order_id, customer_id)).fetchone()
            if not order:
                raise BusinessConflict("Resource not accessible")
            if conn.execute("SELECT 1 FROM returns WHERE tenant_id=? AND order_id=?",
                            (tenant_id, order_id)).fetchone():
                raise BusinessConflict("A return already exists for this order")
            rid = "ret_" + uuid4().hex
            conn.execute("INSERT INTO returns VALUES (?,?,?,?,?,?,?,?,?)", (
                rid, tenant_id, order_id, customer_id, idempotency_key, reason,
                fee_cents, "created", utcnow()))
            row = conn.execute("SELECT * FROM returns WHERE id=?", (rid,)).fetchone()
            result = self.resource(row)
            simulate_timeout = order["return_mode"] == "timeout_after_write"
        # The provider commit is deliberately separate from the gateway update.
        if simulate_timeout:
            raise AmbiguousWrite("Demo transport timeout after provider committed")
        return result

    def find_return(self, *, tenant_id: str, idempotency_key: str) -> dict | None:
        with self.store.tx() as conn:
            row = conn.execute("SELECT * FROM returns WHERE tenant_id=? AND connector_key=?",
                               (tenant_id, idempotency_key)).fetchone()
            return self.resource(row) if row else None
