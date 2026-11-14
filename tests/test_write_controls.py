"""The write kill switch: per tenant and global, fail closed, reads and reconciliation untouched."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.config import Settings
from gateway.engine import Engine

AGENT = {"Authorization": "Bearer demo-agent-key"}
OTHER = {"Authorization": "Bearer demo-other-agent-key"}
OPERATOR = {"Authorization": "Bearer demo-operator-key"}
VIEWER = {"Authorization": "Bearer demo-viewer-key"}
REVIEWER = {"Authorization": "Bearer demo-reviewer-key"}
INPUTS = {"returns.create": lambda order_id: {"order_id": order_id, "reason": "Wrong item"},
          "orders.track": lambda order_id: {"order_id": order_id},
          "products.search": lambda order_id: {"query": "linen"}}


class WriteControlTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db_path = str(Path(temp.name) / "test.db")
        self.start()

    def start(self, **settings):
        self.app = create_app(settings=Settings(db_path=self.db_path, **settings))
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def submit(self, capability="returns.create", order_id="ord_1001", headers=AGENT):
        return self.client.post("/v1/intents", headers={**headers, "Idempotency-Key": str(uuid4())},
                                json={"capability": capability, "input": INPUTS[capability](order_id),
                                      "constraints": {"max_fee_cents": 0}})

    def approve(self, intent):
        return self.client.post(f"/v1/intents/{intent['id']}/approval", headers=OPERATOR,
                                json={"decision": "approve", "plan_hash": intent["approval"]["plan_hash"]})

    def switch(self, enabled, headers=OPERATOR):
        return self.client.put("/v1/controls/writes", headers=headers, json={"writes_enabled": enabled})

    def provider_returns(self, order_id="ord_1001"):
        with self.app.state.store.tx() as conn:
            return conn.execute("SELECT COUNT(*) FROM returns WHERE order_id=?", (order_id,)).fetchone()[0]

    def test_writes_start_enabled_and_only_a_policy_editor_may_flip_them(self):
        current = self.client.get("/v1/controls/writes", headers=VIEWER)
        self.assertEqual(current.status_code, 200, current.text)
        self.assertEqual(current.json(), {"writes_enabled": True, "global_writes_enabled": True,
                                          "tenant_writes_enabled": True, "updated_by": None, "updated_at": None})
        for headers in (AGENT, VIEWER, REVIEWER):
            self.assertEqual(self.switch(False, headers).status_code, 403)
        self.assertTrue(self.client.get("/v1/controls/writes", headers=OPERATOR).json()["writes_enabled"])

        off = self.switch(False)
        self.assertEqual(off.status_code, 200, off.text)
        self.assertEqual((off.json()["writes_enabled"], off.json()["updated_by"]), (False, "operator_demo"))

    def test_a_paused_tenant_refuses_new_returns_while_reads_keep_working(self):
        self.switch(False)
        refused = self.submit()
        self.assertEqual(refused.status_code, 503, refused.text)
        self.assertEqual(refused.json()["detail"]["code"], "writes_disabled")
        for capability in ("orders.track", "products.search"):
            read = self.submit(capability, headers=AGENT)
            self.assertEqual((read.status_code, read.json()["status"]), (200, "succeeded"), read.text)
        self.assertEqual(self.client.get("/v1/intents", headers=VIEWER).status_code, 200)
        self.assertEqual(self.provider_returns(), 0)

    def test_the_switch_is_per_tenant(self):
        self.switch(False)
        other = self.submit(order_id="ord_2001", headers=OTHER)
        self.assertEqual((other.status_code, other.json()["status"]), (200, "pending_approval"), other.text)

    def test_a_pending_approval_waits_while_writes_are_off_and_proceeds_after(self):
        intent = self.submit().json()
        self.switch(False)
        refused = self.approve(intent)
        self.assertEqual(refused.status_code, 503, refused.text)
        current = self.client.get(f"/v1/intents/{intent['id']}", headers=AGENT).json()
        self.assertEqual(current["status"], "pending_approval")
        self.assertEqual(self.provider_returns(), 0)

        self.switch(True)
        approved = self.approve(intent)
        self.assertEqual((approved.status_code, approved.json()["status"]), (200, "succeeded"), approved.text)
        self.assertEqual(self.provider_returns(), 1)

    def test_a_switch_flipped_after_approval_stops_the_inline_write(self):
        intent = self.submit().json()
        prepare = Engine._prepare_operation

        def prepare_then_pause(engine, conn, doc):
            operation = prepare(engine, conn, doc)
            conn.set_write_control(doc["tenant_id"], False, "operator_demo")
            return operation

        with patch.object(Engine, "_prepare_operation", prepare_then_pause):
            response = self.approve(intent)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual((response.json()["status"], response.json()["error"]["code"]), ("failed", "writes_disabled"))
        self.assertEqual(self.provider_returns(), 0)

    def test_the_global_switch_overrides_every_tenant(self):
        self.client.__exit__(None, None, None)
        self.start(writes_enabled=False)
        for headers, order_id in ((AGENT, "ord_1001"), (OTHER, "ord_2001")):
            refused = self.submit(order_id=order_id, headers=headers)
            self.assertEqual(refused.status_code, 503, refused.text)
        self.assertFalse(self.switch(True).json()["writes_enabled"], "a tenant cannot override the global switch")
        self.assertEqual(self.submit("orders.track").status_code, 200)

    def test_the_global_setting_fails_closed_on_anything_but_true_or_false(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertTrue(Settings.from_env().writes_enabled)
        for value, expected in (("true", True), ("false", False), ("FALSE", False)):
            with patch.dict(os.environ, {"GATEWAY_WRITES_ENABLED": value}):
                self.assertIs(Settings.from_env().writes_enabled, expected)
        for typo in ("", "0", "no", "flase"):
            with patch.dict(os.environ, {"GATEWAY_WRITES_ENABLED": typo}), self.assertRaises(ValueError):
                Settings.from_env()


if __name__ == "__main__":
    main()
