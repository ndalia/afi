"""A confirmed proposal runs the gateway's read and verification path against the fake provider."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from unittest import TestCase

from fastapi.testclient import TestClient
import httpx

from gateway.onboarding.__main__ import CREDENTIAL_REF, PROVIDER_TENANT, SEEDED_KEY, seed
from gateway.onboarding.app import create_onboarding_app

EXAMPLES = Path(__file__).resolve().parents[2] / "examples" / "openapi"
ADMIN, TOKEN = "admin-token", "provider-token"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class OnboardingCheckTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = TemporaryDirectory()
        port = free_port()
        cls.base_url = f"http://127.0.0.1:{port}"
        seed(f"{cls.tmp.name}/provider.db")
        cls.process = subprocess.Popen(
            [sys.executable, "-m", "gateway.commerce.fake_provider", "--port", str(port), "--db",
             f"{cls.tmp.name}/provider.db", "--tenant-token", f"{PROVIDER_TENANT}={TOKEN}", "--admin-token", ADMIN],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.admin = httpx.Client(base_url=cls.base_url, headers={"Authorization": f"Bearer {ADMIN}"})
        deadline = time.monotonic() + 15
        while True:
            try:
                cls.admin.get("/_admin/returns", timeout=0.5).raise_for_status()
                break
            except httpx.HTTPError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)

    @classmethod
    def tearDownClass(cls):
        cls.admin.close()
        cls.process.terminate()
        cls.process.wait(10)
        cls.tmp.cleanup()

    def setUp(self):
        previous = os.environ.get(CREDENTIAL_REF)
        os.environ[CREDENTIAL_REF] = TOKEN
        self.addCleanup(lambda: os.environ.pop(CREDENTIAL_REF, None) if previous is None
                        else os.environ.__setitem__(CREDENTIAL_REF, previous))
        self.client = TestClient(create_onboarding_app())
        spec = json.loads((EXAMPLES / "fake-provider.json").read_text())
        spec["servers"] = [{"url": self.base_url}]
        response = self.client.post("/api/proposals", json={"spec": json.dumps(spec), "tenant_id": "fake_shop"})
        self.assertEqual(response.status_code, 200, response.text)
        self.profile = response.json()["profile"]
        self.profile["connectors"][0]["credential_ref"] = CREDENTIAL_REF

    def check(self, **changes):
        body = {"profile": self.profile, "confirm_bindings": True, "confirm_lookup_by_operation": True,
                "operation_key": SEEDED_KEY, **changes}
        return self.client.post("/api/checks", json=body)

    def steps(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        return [(s["status"], s["title"]) for s in response.json()["steps"]]

    def test_confirmed_proposal_reads_and_verifies_without_writing(self):
        response = self.check()
        steps = self.steps(response)
        self.assertTrue(response.json()["ok"], steps)
        self.assertEqual([s for s, _ in steps], ["pass"] * 7)
        evidence = {s["title"]: s["evidence"] for s in response.json()["steps"]}
        order = evidence["orders.track read path: cus_alice looks up ord_1001"]["order"]
        self.assertEqual((order["id"], order["customer_id"]), ("ord_1001", "cus_alice"))
        found = evidence[f"Verification: look up a return by operation key through the pinned verifier: {SEEDED_KEY}"]
        self.assertEqual((found["operation_key"], found["order_id"]), (SEEDED_KEY, "ord_1002"))
        self.assertEqual([r["operation_key"] for r in self.admin.get("/_admin/returns").json()], [SEEDED_KEY])

    def test_verifier_is_not_used_until_lookup_by_operation_is_confirmed(self):
        steps = self.steps(self.check(confirm_lookup_by_operation=False))
        self.assertIn(("skip", "Verification: look up a return by operation key through the pinned verifier"), steps)

    def test_a_key_the_provider_does_not_have_fails_verification(self):
        steps = self.steps(self.check(operation_key="op_never_written"))
        self.assertIn(("fail", "Verification: look up a return by operation key through the pinned verifier: "
                               "op_never_written"), steps)

    def test_refuses_unconfirmed_write_enabled_or_remote_profiles(self):
        write = json.loads(json.dumps(self.profile))
        write["capabilities"].append("returns.create")
        write["connectors"][0]["roles"].append("write")
        write["bindings"]["write"] = "company_api"
        idempotent = json.loads(json.dumps(self.profile))
        idempotent["connectors"][0]["settings"]["idempotent_writes"] = True
        remote = json.loads(json.dumps(self.profile))
        remote["connectors"][0]["settings"]["base_url"] = "https://api.example.com"
        for name, changes, message in (
                ("unconfirmed", {"confirm_bindings": False}, "not confirmed"),
                ("write", {"profile": write}, "never enable writes"),
                ("idempotent", {"profile": idempotent}, "idempotent_writes must stay false"),
                ("remote", {"profile": remote}, "only calls local services")):
            with self.subTest(name):
                response = self.check(**changes)
                self.assertEqual(response.status_code, 409, response.text)
                self.assertIn(message, response.json()["detail"])

    def test_missing_credential_leaves_the_company_unserved(self):
        os.environ.pop(CREDENTIAL_REF)
        steps = self.steps(self.check())
        self.assertEqual(steps[0][0], "fail")
        self.assertEqual(steps[1], ("skip", "orders.track read path: cus_alice looks up ord_1001"))
