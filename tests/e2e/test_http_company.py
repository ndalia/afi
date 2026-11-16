"""CP 06 through the gateway: a company whose every role is served by its own HTTP system.

The fake provider runs in its own process, and effects are read from its admin API, never from gateway tables.
"""
import os
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

from e2e.test_company_profiles import ProfileDir
from fake_provider.test_http_provider import ADMIN, free_port, http_profile
from gateway.app import create_app
from gateway.config import Settings

AGENT = {"Authorization": "Bearer demo-agent-key"}
OPERATOR = {"Authorization": "Bearer demo-operator-key"}
CREDENTIAL = "MAISON_DEMO_OMS_TOKEN"
TOKEN = "tok-maison"
ORDER = "ord_1001"


class HttpCompanyThroughGatewayTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base_url = f"http://127.0.0.1:{free_port()}"
        process = subprocess.Popen(
            [sys.executable, "-m", "gateway.commerce.fake_provider", "--port", self.base_url.rsplit(":", 1)[1],
             "--db", f"{tmp.name}/provider.db", "--tenant-token", f"maison_demo={TOKEN}", "--admin-token", ADMIN],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(process.wait, 10)
        self.addCleanup(process.terminate)
        self.admin = httpx.Client(base_url=self.base_url, headers={"Authorization": f"Bearer {ADMIN}"})
        self.addCleanup(self.admin.close)
        deadline = time.monotonic() + 15
        while True:
            try:
                self.admin.get("/_admin/returns", timeout=0.5).raise_for_status()
                break
            except httpx.HTTPError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)

    def start_gateway(self, credential):
        previous = os.environ.pop(CREDENTIAL, None)
        if previous is not None:
            self.addCleanup(os.environ.__setitem__, CREDENTIAL, previous)
        self.addCleanup(os.environ.pop, CREDENTIAL, None)
        if credential is not None:
            os.environ[CREDENTIAL] = credential
        profiles = ProfileDir(http_profile("maison_demo", self.base_url))
        self.addCleanup(profiles.__exit__, None, None, None)
        self.app = create_app(settings=Settings(db_path=":memory:", company_config=profiles.__enter__()))
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def submit(self, capability, inputs):
        return self.client.post("/v1/intents", headers={**AGENT, "Idempotency-Key": str(uuid4())},
                                json={"capability": capability, "input": inputs, "constraints": {"max_fee_cents": 0}})

    def provider_returns(self):
        return self.admin.get("/_admin/returns").raise_for_status().json()

    def assert_serves_nothing(self):
        workspace = self.client.get("/v1/workspace", headers=OPERATOR)
        self.assertEqual(workspace.status_code, 200, workspace.text)
        self.assertEqual([c["status"] for c in workspace.json()["connectors"]], ["missing_credentials"])
        for value in (CREDENTIAL, self.base_url, "127.0.0.1"):
            self.assertNotIn(value, workspace.text)
        for capability, inputs in (("orders.track", {"order_id": ORDER}),
                                   ("returns.create", {"order_id": ORDER, "reason": "too small"})):
            with self.subTest(capability=capability):
                response = self.submit(capability, inputs)
                self.assertEqual(response.status_code, 403, response.text)
                self.assertEqual(response.json()["detail"]["code"], "capability_not_enabled")
        self.assertEqual(self.provider_returns(), [])

    def test_unset_credential_starts_but_serves_nothing_and_writes_nothing(self):
        self.start_gateway(None)
        self.assert_serves_nothing()

    def test_empty_credential_starts_but_serves_nothing_and_writes_nothing(self):
        self.start_gateway("")
        self.assert_serves_nothing()

    def test_credentialed_company_runs_a_verified_return_on_its_own_system(self):
        self.start_gateway(TOKEN)
        track = self.submit("orders.track", {"order_id": ORDER})
        self.assertEqual(track.status_code, 200, track.text)
        self.assertEqual((track.json()["status"], track.json()["receipt"]["provider"]), ("succeeded", "Fake OMS"))

        intent = self.submit("returns.create", {"order_id": ORDER, "reason": "too small"}).json()
        self.assertEqual(intent["status"], "pending_approval", intent)
        self.assertEqual(self.provider_returns(), [])
        decision = {"decision": "approve", "plan_hash": intent["approval"]["plan_hash"]}
        done = self.client.post(f"/v1/intents/{intent['id']}/approval", headers=OPERATOR, json=decision)
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(done.json()["status"], "succeeded", done.text)

        [record] = self.provider_returns()
        self.assertEqual((record["tenant_id"], record["order_id"], record["customer_id"], record["fee_cents"],
                          record["currency"]), ("maison_demo", ORDER, "cus_alice", 0, "USD"))
        self.assertIn(record["id"], done.text)

        replay = self.client.post(f"/v1/intents/{intent['id']}/approval", headers=OPERATOR, json=decision)
        self.assertEqual(replay.json()["status"], "succeeded", replay.text)
        self.assertEqual(len(self.provider_returns()), 1)
