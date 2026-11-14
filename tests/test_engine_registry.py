"""The engine reads, writes and verifies only through the tenant's bound connectors."""
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.auth import DEMO_PRINCIPALS
from gateway.commerce import (ConnectorRegistry, Guarantees, Order, OrderEvidence, Product,
                              ReturnRecord, TenantConnectors, VerificationUnavailable)
from gateway.commerce.demo import demo_profile
from gateway.config import Settings
from gateway.db import utcnow
from gateway.models import IntentRequest

AGENT = {"Authorization": "Bearer demo-agent-key"}
OPERATOR = {"Authorization": "Bearer demo-operator-key"}
CUSTOMER = DEMO_PRINCIPALS["demo-agent-key"].customer_id


class FakeCommerce:
    """A company's own system: it answers the typed contract and records what it was asked.

    It has no `provider` attribute: the contract does not require one, the company profile names it.
    """
    guarantees = Guarantees(idempotent_by_key=True, lookup_by_key=True, absence_authoritative_after_seconds=0)

    def __init__(self, customer_id=CUSTOMER):
        self.customer_id, self.calls = customer_id, []

    def search_products(self, ctx, query):
        self.calls.append(("search_products", ctx))
        return [Product(id="sku_fake", name="Fake chair", description="From the company's own catalog",
                        price_cents=1000, currency="USD", inventory=1)]

    def get_order(self, ctx, order_id):
        self.calls.append(("get_order", ctx))
        return Order(id=order_id, customer_id=self.customer_id, status="delivered", delivered_at=utcnow(),
                     total_cents=1000, currency="USD", carrier="FakeShip", tracking_number="FAKE1")

    def order_evidence(self, ctx, order_id):
        self.calls.append(("order_evidence", ctx))
        return OrderEvidence(order_id=order_id, customer_id=self.customer_id, status="delivered",
                             delivered_at=utcnow(), return_exists=False, as_of=utcnow(), source="fake-company-system")

    def create_return(self, ctx, request):
        self.calls.append(("create_return", ctx))
        return self._record(request.operation_key)

    def find_return(self, ctx, operation_key):
        self.calls.append(("find_return", ctx))
        return self._record(operation_key)

    def _record(self, operation_key):
        return ReturnRecord(return_id="ret_fake", order_id="ord_1001", customer_id=self.customer_id,
                            status="created", operation_key=operation_key, fee_cents=0, currency="USD")


def registry_of(**tenants) -> ConnectorRegistry:
    return ConnectorRegistry({
        tenant: TenantConnectors.from_profile(demo_profile(tenant), {"demo": lambda spec, credential: instance})
        for tenant, instance in tenants.items()})


def set_policy(app, **changes):
    with app.state.store.tx() as conn:
        policy = json.loads(conn.execute("SELECT policy FROM tenants WHERE id='maison_demo'").fetchone()[0])
        policy.update(changes, version=policy["version"] + 1)
        conn.execute("UPDATE tenants SET policy=? WHERE id='maison_demo'", (json.dumps(policy),))


class EngineRoutingTests(TestCase):
    def client(self):
        app = create_app(settings=Settings(db_path=":memory:"))
        client = TestClient(app)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        return app, client

    def submit(self, client, capability="returns.create", inputs=None):
        return client.post("/v1/intents", headers={**AGENT, "Idempotency-Key": str(uuid4())},
                           json={"capability": capability, "constraints": {"max_fee_cents": 0},
                                 "input": inputs or {"order_id": "ord_1001", "reason": "Wrong item"}})

    def approve(self, client, intent):
        return client.post(f"/v1/intents/{intent['id']}/approval", headers=OPERATOR,
                           json={"decision": "approve", "plan_hash": intent["approval"]["plan_hash"]})

    def test_dispatch_facts_skip_only_the_provider_read_when_asked(self):
        app, client = self.client()
        company = FakeCommerce()
        engine = app.state.engine
        engine.registry = registry_of(maison_demo=company)
        intent = self.submit(client).json()
        operation = SimpleNamespace(tenant_id="maison_demo", intent_id=intent["id"], workflow_version="v1",
                                    connector_version="v1", lease_expires_at=None)
        now = datetime.now(timezone.utc)
        reads = lambda: sum(call[0] == "order_evidence" for call in company.calls)
        before = reads()
        self.assertIsNone(engine.facts(operation, now, read_provider=False).eligibility_violation)
        self.assertEqual(reads(), before)
        engine.facts(operation, now)
        self.assertEqual(reads(), before + 1)
        engine.enabled_capabilities = lambda tenant_id: frozenset()
        self.assertEqual(engine.facts(operation, now, read_provider=False).eligibility_violation,
                         "connector_unavailable")

    def operation(self, app, intent_id) -> dict:
        with app.state.store.tx() as conn:
            row = conn.execute("SELECT * FROM operations WHERE intent_id=?", (intent_id,)).fetchone()
        return {"state": row["state"], "request": json.loads(row["request"])}

    def test_reads_come_from_the_tenants_own_connector_and_no_other_tenants(self):
        app, client = self.client()
        mine, theirs = FakeCommerce(), FakeCommerce()
        app.state.engine.registry = registry_of(maison_demo=mine, other_demo=theirs)
        response = self.submit(client, "products.search", {"query": "chair"})
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual([p["id"] for p in body["result"]["products"]], ["sku_fake"])
        # The receipt names the provider the company profile declares for its read binding.
        self.assertEqual(body["receipt"]["provider"], demo_profile("maison_demo")["connectors"][0]["provider"])
        self.assertEqual([call for call, _ in mine.calls], ["search_products"])
        self.assertEqual(theirs.calls, [])
        ctx = mine.calls[0][1]
        self.assertEqual((ctx.tenant_id, ctx.customer_id), ("maison_demo", CUSTOMER))

    def test_connector_evidence_decides_ownership_not_a_gateway_table(self):
        app, client = self.client()
        app.state.engine.registry = registry_of(maison_demo=FakeCommerce(customer_id="cus_someone_else"))
        body = self.submit(client).json()
        self.assertEqual((body["status"], body["error"]["code"]), ("denied", "resource_not_accessible"))

    def test_a_cached_read_does_not_call_the_company_again(self):
        app, client = self.client()
        mine = FakeCommerce()
        app.state.engine.registry = registry_of(maison_demo=mine)
        first = self.submit(client, "orders.track", {"order_id": "ord_1001"})
        second = self.submit(client, "orders.track", {"order_id": "ord_1001"})
        self.assertEqual(first.json()["receipt"]["verification"], "authoritative_read")
        self.assertEqual(second.json()["receipt"]["verification"], "cached_read")
        # Ownership is still checked against the company on the cached read.
        self.assertEqual([call for call, _ in mine.calls],
                         ["order_evidence", "get_order", "order_evidence"])

    def test_a_cached_read_is_not_served_after_the_capability_is_rebound(self):
        app, client = self.client()
        first, second = FakeCommerce(), FakeCommerce()
        app.state.engine.registry = registry_of(maison_demo=first)
        self.assertEqual(self.submit(client, "orders.track", {"order_id": "ord_1001"})
                         .json()["receipt"]["verification"], "authoritative_read")
        rebound = demo_profile("maison_demo")
        rebound["connectors"][0]["settings"] = {"base_url": "https://new-system.example.com"}
        app.state.engine.registry = ConnectorRegistry({"maison_demo": TenantConnectors.from_profile(
            rebound, {"demo": lambda spec, credential: second})})
        body = self.submit(client, "orders.track", {"order_id": "ord_1001"}).json()
        self.assertEqual(body["receipt"]["verification"], "authoritative_read")
        self.assertIn("get_order", [call for call, _ in second.calls])

    def test_a_transfer_at_the_company_blocks_a_stored_intent_even_when_the_gateway_table_disagrees(self):
        app, client = self.client()
        mine = FakeCommerce()
        app.state.engine.registry = registry_of(maison_demo=mine)
        headers = {**AGENT, "Idempotency-Key": "stored-order-read"}
        body = {"capability": "orders.track", "input": {"order_id": "ord_1001"}}
        intent = client.post("/v1/intents", headers=headers, json=body).json()
        self.assertEqual(client.get(f"/v1/intents/{intent['id']}", headers=AGENT).status_code, 200)
        mine.customer_id = "cus_bob"  # the company moved the order; the gateway's own table still says otherwise
        with app.state.store.tx() as conn:
            self.assertTrue(conn.execute("SELECT 1 FROM orders WHERE id='ord_1001' AND customer_id=?",
                                         (CUSTOMER,)).fetchone())
        saved = client.get(f"/v1/intents/{intent['id']}", headers=AGENT)
        replay = client.post("/v1/intents", headers=headers, json=body)
        for response in (saved, replay):
            self.assertEqual(response.status_code, 404, response.text)
            self.assertNotIn("ord_1001", response.text)

    def test_an_unreadable_order_connector_does_not_confirm_access_to_a_stored_intent(self):
        app, client = self.client()
        mine = FakeCommerce()
        app.state.engine.registry = registry_of(maison_demo=mine)
        intent = client.post("/v1/intents", headers={**AGENT, "Idempotency-Key": "outage-read"},
                             json={"capability": "orders.track", "input": {"order_id": "ord_1001"}}).json()
        with patch.object(mine, "order_evidence", side_effect=VerificationUnavailable("company system down")):
            response = client.get(f"/v1/intents/{intent['id']}", headers=AGENT)
        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(response.json()["detail"]["code"], "connector_unavailable")

    def test_a_replayed_denial_needs_no_connector_and_a_changed_payload_still_conflicts(self):
        app, client = self.client()
        mine = FakeCommerce(customer_id="cus_someone_else")
        app.state.engine.registry = registry_of(maison_demo=mine)
        headers = {**AGENT, "Idempotency-Key": "denied-replay"}
        body = {"capability": "orders.track", "input": {"order_id": "ord_1001"}}
        denied = client.post("/v1/intents", headers=headers, json=body).json()
        self.assertEqual((denied["status"], denied["error"]["code"]), ("denied", "resource_not_accessible"))
        with patch.object(mine, "order_evidence", side_effect=VerificationUnavailable("company system down")):
            replay = client.post("/v1/intents", headers=headers, json=body)
            changed = client.post("/v1/intents", headers=headers,
                                  json={"capability": "orders.track", "input": {"order_id": "ord_1003"}})
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual(replay.json()["status"], "denied")
        self.assertEqual(changed.status_code, 409, changed.text)
        self.assertEqual(changed.json()["detail"]["code"], "idempotency_conflict")

    def test_a_removed_company_profile_fails_a_stored_order_read_closed(self):
        app, client = self.client()
        app.state.engine.registry = registry_of(maison_demo=FakeCommerce())
        intent = client.post("/v1/intents", headers={**AGENT, "Idempotency-Key": "profile-removed"},
                             json={"capability": "orders.track", "input": {"order_id": "ord_1001"}}).json()
        app.state.engine.registry = registry_of(other_demo=FakeCommerce())
        response = client.get(f"/v1/intents/{intent['id']}", headers=AGENT)
        self.assertEqual(response.status_code, 404, response.text)
        self.assertNotIn("ord_1001", response.text)

    def test_the_operation_carries_the_worker_request_shape_and_the_connector_pin(self):
        app, client = self.client()
        intent = self.submit(client).json()
        self.assertEqual(self.approve(client, intent).json()["status"], "succeeded")
        request = self.operation(app, intent["id"])["request"]
        self.assertEqual({k: request[k] for k in ("customer_id", "grant_id", "order_id", "reason", "fee_cents",
                                                  "currency")},
                         {"customer_id": CUSTOMER, "grant_id": "grant_demo_alice", "order_id": "ord_1001",
                          "reason": "Wrong item", "fee_cents": 0, "currency": "USD"})
        self.assertEqual(request["connector_pin"], {
            "write": "demo_commerce", "verify": "demo_commerce", "contract_version": "1",
            "write_fingerprint": request["connector_pin"]["write_fingerprint"],
            "verify_fingerprint": request["connector_pin"]["verify_fingerprint"]})

    def test_a_verified_receipt_names_the_connector_provider_from_the_profile(self):
        app, client = self.client()
        app.state.engine.registry = registry_of(maison_demo=FakeCommerce())
        intent = self.submit(client).json()
        receipt = self.approve(client, intent).json()["receipt"]
        self.assertEqual(receipt["provider"], demo_profile("maison_demo")["connectors"][0]["provider"])

    def test_reconciliation_uses_the_operations_customer_not_the_operators(self):
        app, client = self.client()
        mine = FakeCommerce()
        app.state.engine.registry = registry_of(maison_demo=mine)
        intent = self.submit(client).json()
        self.assertEqual(self.approve(client, intent).json()["status"], "succeeded")
        verifications = [ctx for call, ctx in mine.calls if call == "find_return"]
        self.assertTrue(verifications)
        for ctx in verifications:
            self.assertEqual((ctx.tenant_id, ctx.customer_id), ("maison_demo", CUSTOMER))

    def test_an_unavailable_verifier_is_never_read_as_a_missing_return(self):
        app, client = self.client()
        mine = FakeCommerce()
        app.state.engine.registry = registry_of(maison_demo=mine)
        intent = self.submit(client).json()
        with patch.object(mine, "find_return", side_effect=VerificationUnavailable("verifier down")):
            response = self.approve(client, intent)
        body = response.json()
        self.assertEqual((body["status"], body["error"]["code"]), ("verification_pending", "verification_unavailable"))
        self.assertIsNone(body["receipt"])
        self.assertEqual(self.operation(app, intent["id"])["state"], "prepared")

    def test_a_repointed_connector_cannot_resolve_an_operation_pinned_to_the_old_one(self):
        app, client = self.client()
        mine = FakeCommerce()
        app.state.engine.registry = registry_of(maison_demo=mine)
        intent = self.submit(client).json()
        with patch.object(mine, "create_return", side_effect=TimeoutError):
            self.assertEqual(self.approve(client, intent).json()["status"], "verification_pending")
        repointed = demo_profile("maison_demo")
        repointed["connectors"][0]["settings"] = {"base_url": "https://new-system.example.com"}
        app.state.engine.registry = ConnectorRegistry({"maison_demo": TenantConnectors.from_profile(
            repointed, {"demo": lambda spec, credential: mine})})
        body = client.post(f"/v1/intents/{intent['id']}/reconcile", headers=OPERATOR).json()
        self.assertEqual((body["status"], body["error"]["code"]), ("verification_pending", "verification_unavailable"))
        self.assertEqual([call for call, _ in mine.calls if call == "find_return"], [])

    def test_an_approval_required_mid_plan_still_holds_the_return(self):
        app, client = self.client()
        mine = FakeCommerce()
        app.state.engine.registry = registry_of(maison_demo=mine)
        set_policy(app, require_return_approval=False)
        order_evidence = mine.order_evidence

        def require_approval_meanwhile(ctx, order_id):
            set_policy(app, require_return_approval=True)
            return order_evidence(ctx, order_id)

        with patch.object(mine, "order_evidence", require_approval_meanwhile):
            body = self.submit(client).json()
        self.assertEqual(body["status"], "pending_approval")
        self.assertEqual([call for call, _ in mine.calls if call == "create_return"], [])

    def test_a_company_without_a_usable_write_connector_is_denied_before_any_plan(self):
        app, _ = self.client()
        profile = demo_profile("maison_demo")
        reader = {**profile["connectors"][0], "id": "company_reads", "roles": ["read"]}
        writer = {**profile["connectors"][0], "id": "company_writes", "roles": ["write", "verify"], "enabled": False}
        profile.update(connectors=[reader, writer],
                       bindings={"read": "company_reads", "write": "company_writes", "verify": "company_writes"})
        app.state.engine.registry = ConnectorRegistry({"maison_demo": TenantConnectors.from_profile(
            profile, {"demo": lambda spec, credential: FakeCommerce()})})
        body = app.state.engine.create(DEMO_PRINCIPALS["demo-agent-key"], IntentRequest(
            capability="returns.create", input={"order_id": "ord_1001", "reason": "Wrong item"}), str(uuid4()))
        self.assertEqual((body["status"], body["error"]["code"]), ("denied", "connector_unavailable"))
        with app.state.store.tx() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM operations").fetchone()[0], 0)


if __name__ == "__main__":
    main()
