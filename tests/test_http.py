"""HTTP request boundaries for the local demo."""
from unittest import TestCase

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from gateway.app import ConsoleAssets, create_app
from gateway.config import Settings


class HttpBoundaryTests(TestCase):
    def setUp(self):
        self.app = create_app(settings=Settings(db_path=":memory:"))
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def submit(self, body, headers=None):
        return self.client.post("/v1/intents", json=body, headers=headers or {
            "Authorization": "Bearer demo-agent-key", "Idempotency-Key": "request-1"})

    def assert_no_work(self):
        response = self.client.get("/v1/metrics", headers={"Authorization": "Bearer demo-operator-key"})
        self.assertEqual(response.json()["total_intents"], 0)
        self.assertEqual(response.json()["connector_writes"], 0)

    def test_operation_receipt_permissions_and_tenant_isolation(self):
        intent = self.submit({"capability": "products.search"}).json()
        path = f"/v1/intents/{intent['id']}/receipt"
        viewer = {"Authorization": "Bearer demo-viewer-key"}
        response = self.client.get(path, headers=viewer)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["outcome"], "completed")
        self.assertEqual(response.json()["version"], "operation-receipt/v1")
        self.assertEqual(self.client.get(path, headers={"Authorization": "Bearer demo-agent-key"}).status_code, 403)
        other = self.submit({"capability": "products.search"}, headers={
            "Authorization": "Bearer demo-other-agent-key", "Idempotency-Key": "other"}).json()
        self.assertEqual(self.client.get(f"/v1/intents/{other['id']}/receipt", headers=viewer).status_code, 404)

    def test_whitespace_is_not_a_return_reason(self):
        response = self.submit({"capability": "returns.create", "input": {
            "order_id": "ord_1001", "reason": " \t\n "}})
        self.assertEqual(response.status_code, 422, response.text)
        self.assert_no_work()

    def test_duplicate_credentials_are_rejected_without_selecting_an_identity(self):
        response = self.submit({"capability": "products.search"}, headers=[
            ("Authorization", "Bearer demo-agent-key"),
            ("Authorization", "Bearer demo-other-agent-key"),
            ("Idempotency-Key", "request-1")])
        self.assertEqual(response.status_code, 401, response.text)
        self.assert_no_work()

    def test_duplicate_idempotency_keys_are_rejected_without_selecting_a_request(self):
        response = self.submit({"capability": "products.search"}, headers=[
            ("Authorization", "Bearer demo-agent-key"),
            ("Idempotency-Key", "request-1"), ("Idempotency-Key", "request-2")])
        self.assertEqual(response.status_code, 422, response.text)
        self.assert_no_work()

    def test_validation_errors_do_not_echo_payload_values(self):
        secret = "not-a-real-provider-token"
        response = self.submit({"capability": secret, "input": {"secret": secret}})
        self.assertEqual(response.status_code, 422)
        self.assertNotIn(secret, response.text)
        self.assert_no_work()

    def test_equivalent_default_inputs_replay_the_same_intent(self):
        first = self.submit({"capability": "products.search"})
        replay = self.submit({"capability": "products.search", "input": {
            "query": "", "max_price_cents": None}, "constraints": {"max_fee_cents": 0}})
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual(first.json()["id"], replay.json()["id"])


class DemoCredentialAssetTests(TestCase):
    static = Path(__file__).parent.parent / "gateway" / "static"

    def assets(self, demo):
        app = FastAPI()
        app.mount("/static", ConsoleAssets(directory=self.static, demo=demo), name="static")
        return TestClient(app)

    def test_demo_mode_serves_demo_credentials(self):
        client = TestClient(create_app(settings=Settings(db_path=":memory:")))
        response = client.get("/static/demo.js")
        self.assertEqual(response.status_code, 200)
        self.assertIn("demo-operator-key", response.text)

    def test_outside_demo_mode_demo_credentials_are_not_served(self):
        client = self.assets(demo=False)
        for path in ("/static/demo.js", "/static/./demo.js", "/static/x/../demo.js"):
            response = client.get(path)
            self.assertEqual(response.status_code, 404, path)
            self.assertNotIn("demo-operator-key", response.text)
        self.assertEqual(client.get("/static/app.js").status_code, 200)
