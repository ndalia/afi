"""The local fixture connector: reads, writes and verifies against the demo SQLite store.

It shares the gateway's database, so it cannot show cross-process failure; the
fake HTTP provider does that. It is mock-only and serves all three roles.
"""
from uuid import uuid4

from ..db import Store, utcnow
from .contract import (AmbiguousOutcome, CommerceContext, Guarantees, KnownRejection, Order, OrderEvidence,
                       Product, ProductQuery, ReturnRecord, ReturnRequest, VerificationUnavailable)

DEMO_LABEL = "DEMO ONLY — no shipping label or refund has been issued"


class DemoConnector:
    provider = "demo-commerce"
    guarantees = Guarantees(idempotent_by_key=True, lookup_by_key=True, absence_authoritative_after_seconds=0)

    def __init__(self, store: Store):
        self.store = store

    @staticmethod
    def _return(row) -> ReturnRecord:
        return ReturnRecord(return_id=row["id"], order_id=row["order_id"], customer_id=row["customer_id"],
                            status=row["status"], operation_key=row["connector_key"], fee_cents=row["fee_cents"],
                            currency="USD", created_at=row["created_at"], label=DEMO_LABEL)

    @staticmethod
    def _owned_order(conn, ctx: CommerceContext, order_id: str):
        return conn.execute("SELECT * FROM orders WHERE tenant_id=? AND id=? AND customer_id=?",
                            (ctx.tenant_id, order_id, ctx.customer_id)).fetchone()

    def search_products(self, ctx: CommerceContext, query: ProductQuery) -> list[Product]:
        with self.store.tx() as conn:
            rows = conn.execute("SELECT * FROM products WHERE tenant_id=? ORDER BY price_cents",
                                (ctx.tenant_id,)).fetchall()
        text = query.query.lower()
        return [Product.model_validate(dict(row)) for row in rows
                if text in (row["name"] + " " + row["description"]).lower()
                and (query.max_price_cents is None or row["price_cents"] <= query.max_price_cents)]

    def get_order(self, ctx: CommerceContext, order_id: str) -> Order | None:
        with self.store.tx() as conn:
            row = self._owned_order(conn, ctx, order_id)
        return Order.model_validate(dict(row)) if row else None

    def order_evidence(self, ctx: CommerceContext, order_id: str) -> OrderEvidence | None:
        with self.store.tx() as conn:
            row = self._owned_order(conn, ctx, order_id)
            if not row:
                return None
            exists = conn.execute("SELECT 1 FROM returns WHERE tenant_id=? AND order_id=?",
                                  (ctx.tenant_id, order_id)).fetchone() is not None
        return OrderEvidence(order_id=row["id"], customer_id=row["customer_id"], status=row["status"],
                             delivered_at=row["delivered_at"], return_exists=exists, as_of=utcnow(),
                             source=self.provider)

    def create_return(self, ctx: CommerceContext, request: ReturnRequest) -> ReturnRecord:
        if request.currency != "USD":
            raise KnownRejection("The demo provider only records USD returns", code="unsupported_currency")
        with self.store.tx() as conn:
            existing = conn.execute("SELECT * FROM returns WHERE tenant_id=? AND connector_key=?",
                                    (ctx.tenant_id, request.operation_key)).fetchone()
            if existing:
                expected = (ctx.customer_id, request.order_id, request.reason, request.fee_cents)
                actual = tuple(existing[k] for k in ("customer_id", "order_id", "reason", "fee_cents"))
                if actual != expected:
                    raise KnownRejection("Provider idempotency payload mismatch", code="idempotency_conflict")
                return self._return(existing)
            order = self._owned_order(conn, ctx, request.order_id)
            if not order:
                raise KnownRejection("Resource not accessible", code="resource_not_accessible")
            if conn.execute("SELECT 1 FROM returns WHERE tenant_id=? AND order_id=?",
                            (ctx.tenant_id, request.order_id)).fetchone():
                raise KnownRejection("A return already exists for this order", code="return_already_exists")
            rid = "ret_" + uuid4().hex
            conn.execute("INSERT INTO returns VALUES (?,?,?,?,?,?,?,?,?)", (
                rid, ctx.tenant_id, request.order_id, ctx.customer_id, request.operation_key, request.reason,
                request.fee_cents, "created", utcnow()))
            record = self._return(conn.execute("SELECT * FROM returns WHERE id=?", (rid,)).fetchone())
            simulate_timeout = order["return_mode"] == "timeout_after_write"
        # The provider commit is deliberately separate from the gateway update.
        if simulate_timeout:
            raise AmbiguousOutcome("Demo transport timeout after provider committed")
        return record

    def find_return(self, ctx: CommerceContext, operation_key: str) -> ReturnRecord | None:
        if ctx.customer_id is None:
            raise VerificationUnavailable("Reconciliation needs the operation's customer in ctx")
        with self.store.tx() as conn:
            row = conn.execute("SELECT * FROM returns WHERE tenant_id=? AND customer_id=? AND connector_key=?",
                               (ctx.tenant_id, ctx.customer_id, operation_key)).fetchone()
        return self._return(row) if row else None


def demo_profile(tenant_id: str) -> dict:
    """A mock-environment profile binding every capability to the local fixture connector."""
    return {"tenant_id": tenant_id, "display_name": tenant_id, "environment": "mock", "currency": "USD",
            "capabilities": ["products.search", "orders.track", "returns.create"],
            "connectors": [{"id": "demo_commerce", "kind": "demo", "provider": DemoConnector.provider,
                            "roles": ["read", "write", "verify"]}],
            "bindings": {"read": "demo_commerce", "write": "demo_commerce", "verify": "demo_commerce"}}


def demo_factories(store: Store) -> dict:
    return {"demo": lambda spec, credential: DemoConnector(store)}
