"""Black-box HTTP helpers shared by the independent isolation suite."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.auth import DEMO_PRINCIPALS
from gateway.config import Settings

ALICE = {"Authorization": "Bearer demo-agent-key"}
BOB = {"Authorization": "Bearer demo-other-agent-key"}
OPERATOR = {"Authorization": "Bearer demo-operator-key"}


class GatewayCase(TestCase):
    """Each test gets a fresh in-memory gateway and talks to it only over HTTP."""

    settings: dict = {}

    def setUp(self):
        self.app = create_app(settings=Settings(db_path=":memory:", **self.settings))
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def submit(self, headers, capability, inputs, *, key=None, max_fee_cents=0):
        return self.client.post(
            "/v1/intents", headers={**headers, "Idempotency-Key": key or str(uuid4())},
            json={"capability": capability, "input": inputs, "constraints": {"max_fee_cents": max_fee_cents}})

    def pending_return(self, order_id="ord_1001", headers=ALICE, **kwargs):
        response = self.submit(headers, "returns.create", {"order_id": order_id, "reason": "Wrong item"}, **kwargs)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "pending_approval", response.text)
        return response.json()

    def decide(self, intent, decision="approve", headers=OPERATOR):
        return self.client.post(f"/v1/intents/{intent['id']}/approval", headers=headers,
                                json={"decision": decision, "plan_hash": intent["approval"]["plan_hash"]})

    def provider_returns(self, tenant_id="maison_demo"):
        """Count effects at the provider's own records, not via gateway metrics."""
        with self.app.state.store.tx() as conn:
            return conn.execute("SELECT COUNT(*) FROM returns WHERE tenant_id=?", (tenant_id,)).fetchone()[0]

    def principal(self, key, **changes):
        """Temporarily change what a demo credential maps to (revocation, rebinding)."""
        return patch.dict(DEMO_PRINCIPALS, {key: replace(DEMO_PRINCIPALS[key], **changes)})

    def assert_not_found_without_leak(self, response, *secrets):
        self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual(response.json()["detail"], {"code": "not_found", "message": "Intent not found"})
        for secret in secrets:
            self.assertNotIn(secret, response.text)
