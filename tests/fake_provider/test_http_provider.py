"""Cross-process checks: the HTTP connector against the fake provider running in its own process."""
import socket
import json
import os
from pathlib import Path
from unittest.mock import patch
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from unittest import TestCase, main

import httpx
from fastapi.testclient import TestClient
from gateway.app import create_app
from gateway.config import Settings

from gateway.commerce import (AmbiguousOutcome, CommerceContext, ConnectorConfigError, ConnectorRegistry,
                              InvalidEvidence, KnownRejection, ProductQuery, ReturnRequest, SafePreDispatchFailure,
                              VerificationUnavailable, HttpCommerceConnector, http_factory)
from gateway.company import ConnectorConfig
from gateway.db import Store

ADMIN = "fake-admin-token"
ALICE = CommerceContext("maison_demo", "cus_alice")
BOB = CommerceContext("maison_demo", "cus_bob")


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def http_profile(tenant_id: str, base_url: str, **guarantees) -> dict:
    settings = {"base_url": base_url, "timeout_ms": 400, "idempotent_writes": True, "lookup_by_operation": True,
                **guarantees}
    return {"tenant_id": tenant_id, "display_name": tenant_id, "environment": "sandbox", "currency": "USD",
            "capabilities": ["products.search", "orders.track", "returns.create"],
            "connectors": [{"id": "oms", "kind": "http", "provider": "Fake OMS", "roles": ["read", "write", "verify"],
                            "settings": settings, "credential_ref": f"{tenant_id.upper()}_OMS_TOKEN"}],
            "bindings": {"read": "oms", "write": "oms", "verify": "oms"}}


def request(order_id="ord_1001", key="op_1", **changes) -> ReturnRequest:
    return ReturnRequest(**{"order_id": order_id, "reason": "Wrong item", "fee_cents": 0, "currency": "USD",
                            "operation_key": key, **changes})


class FakeProviderTests(TestCase):
    def test_gateway_receipt_for_unresolved_http_write(self):
        profile = Path(self.tmp.name) / "company.json"
        profile.write_text(json.dumps(http_profile("maison_demo", self.base_url)))
        self.fault("create_return", "timeout")
        with patch.dict(os.environ, {"MAISON_DEMO_OMS_TOKEN": "tok-maison"}):
            with TestClient(create_app(settings=Settings(db_path=":memory:", company_config=str(profile)))) as client:
                agent = {"Authorization": "Bearer demo-agent-key", "Idempotency-Key": "receipt-timeout"}
                operator = {"Authorization": "Bearer demo-operator-key"}
                response = client.post("/v1/intents", headers=agent, json={"capability": "returns.create",
                                       "input": {"order_id": "ord_1001", "reason": "Wrong item"}})
                self.assertEqual(response.status_code, 200, response.text)
                intent = response.json()
                approved = client.post(f"/v1/intents/{intent['id']}/approval", headers=operator,
                                       json={"decision": "approve", "plan_hash": intent["approval"]["plan_hash"]})
                self.assertEqual(approved.status_code, 200, approved.text)
                receipt = client.get(f"/v1/intents/{intent['id']}/receipt", headers=operator)
                self.assertEqual(receipt.status_code, 200, receipt.text)
                self.assertEqual(receipt.json()["outcome"], "unresolved")
                self.assertEqual(receipt.json()["environment"], "sandbox")
                self.assertIn("Nothing will be resent", receipt.json()["unresolved"][0])
                self.assertEqual(self.provider_returns(), [])

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = f"{self.tmp.name}/provider.db"
        self.port = free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.start_provider()
        secrets = {"MAISON_DEMO_OMS_TOKEN": "tok-maison", "OTHER_DEMO_OMS_TOKEN": "tok-other"}
        registry = ConnectorRegistry.from_profiles(
            [http_profile("maison_demo", self.base_url), http_profile("other_demo", self.base_url)],
            {"http": http_factory}, credentials=secrets.get)
        tenant = registry.tenant("maison_demo")
        pin = tenant.pin("returns.create")
        self.reader, self.writer, self.verifier = (tenant.reader("orders.track"), tenant.pinned_writer(pin),
                                                   tenant.pinned_verifier(pin))
        self.other_reader = registry.tenant("other_demo").reader("orders.track")
        self.addCleanup(self.reader.close)
        self.addCleanup(self.other_reader.close)
        self.admin = httpx.Client(base_url=self.base_url, headers={"Authorization": f"Bearer {ADMIN}"})
        self.addCleanup(self.admin.close)

    def start_provider(self):
        self.process = subprocess.Popen(
            [sys.executable, "-m", "gateway.commerce.fake_provider", "--port", str(self.port), "--db", self.db_path,
             "--tenant-token", "maison_demo=tok-maison", "--tenant-token", "other_demo=tok-other",
             "--admin-token", ADMIN], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(self.stop_provider)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                httpx.get(self.base_url + "/docs", timeout=0.5).close()
                return
            except httpx.HTTPError:
                time.sleep(0.05)
        raise RuntimeError("fake provider did not start")

    def stop_provider(self):
        if self.process.poll() is None:
            self.process.terminate()
            self.process.wait(10)

    def fault(self, operation, mode, **extra):
        self.admin.post("/_admin/faults", json={"operation": operation, "mode": mode, **extra}).raise_for_status()

    def provider_returns(self):
        return self.admin.get("/_admin/returns").raise_for_status().json()

    def test_reads_drop_provider_fields_and_stay_in_tenant_and_customer_scope(self):
        products = self.reader.search_products(ALICE, ProductQuery("daily", 5000))
        self.assertEqual([p.name for p in products], ["Gentle Cleanser"])
        self.assertNotIn("provider_sku", products[0].model_dump())
        order = self.reader.get_order(ALICE, "ord_1001")
        self.assertNotIn("internal_margin_cents", order.model_dump())
        self.assertIsNone(self.reader.get_order(BOB, "ord_1001"))
        self.assertIsNone(self.other_reader.get_order(CommerceContext("other_demo", "cus_alice"), "ord_1001"))
        self.fault("get_order", "foreign_record")
        with self.assertRaises(InvalidEvidence):
            self.reader.get_order(BOB, "ord_1001")

    def test_gateway_rollback_cannot_undo_a_committed_provider_effect(self):
        gateway = Store(":memory:")
        self.addCleanup(gateway.close)
        self.fault("create_return", "commit_then_timeout")
        with self.assertRaises(AmbiguousOutcome):
            with gateway.tx() as conn:
                conn.execute("INSERT INTO operations VALUES ('op_1','maison_demo','int_1','op_1','dispatching','{}',"
                             "NULL,'t','t')")
                self.writer.create_return(ALICE, request())
        self.assertIsNone(gateway.conn.execute("SELECT 1 FROM operations").fetchone())
        self.assertEqual(len(self.provider_returns()), 1)

    def test_stable_key_reconciles_the_original_record_without_a_second_create(self):
        self.fault("create_return", "commit_then_timeout")
        with self.assertRaises(AmbiguousOutcome):
            self.writer.create_return(ALICE, request())
        found = self.verifier.find_return(ALICE, "op_1")
        self.assertEqual(found.order_id, "ord_1001")
        self.assertEqual(self.writer.create_return(ALICE, request()).return_id, found.return_id)
        self.assertEqual(len(self.provider_returns()), 1)
        with self.assertRaises(KnownRejection) as changed:
            self.writer.create_return(ALICE, request(reason="Changed my mind"))
        self.assertEqual(changed.exception.code, "idempotency_key_reused")

    def test_timeout_without_commit_is_still_ambiguous_and_absence_proves_nothing(self):
        self.fault("create_return", "timeout")
        with self.assertRaises(AmbiguousOutcome):
            self.writer.create_return(ALICE, request())
        self.assertIsNone(self.verifier.find_return(ALICE, "op_1"))
        with self.assertRaises(VerificationUnavailable):
            self.verifier.find_return(CommerceContext(ALICE.tenant_id, None), "op_1")
        self.assertIsNone(self.writer.guarantees.absence_authoritative_after_seconds)
        self.assertEqual(self.provider_returns(), [])

    def test_conflict_and_duplicate_order_are_known_rejections(self):
        self.fault("create_return", "conflict")
        with self.assertRaises(KnownRejection) as conflict:
            self.writer.create_return(ALICE, request())
        self.assertEqual(conflict.exception.code, "provider_conflict")
        self.writer.create_return(ALICE, request())
        with self.assertRaises(KnownRejection) as duplicate:
            self.writer.create_return(ALICE, request(key="op_2"))
        self.assertEqual(duplicate.exception.code, "return_already_exists")
        with self.assertRaises(KnownRejection):
            self.writer.create_return(BOB, request(key="op_3"))

    def test_malformed_or_foreign_evidence_never_verifies(self):
        self.fault("create_return", "malformed")
        with self.assertRaises(InvalidEvidence):
            self.writer.create_return(ALICE, request())
        self.fault("find_return", "malformed")
        with self.assertRaises(InvalidEvidence):
            self.verifier.find_return(ALICE, "op_1")
        self.writer.create_return(BOB, request("ord_1003", "op_bob"))
        self.fault("find_return", "foreign_record")
        with self.assertRaises(InvalidEvidence):
            self.verifier.find_return(ALICE, "op_1")
        with self.assertRaises(InvalidEvidence):
            self.verifier.find_return(ALICE, "op_bob")

    def test_verifier_outage_and_stale_reads_are_not_absence_or_success(self):
        self.writer.create_return(ALICE, request())
        self.fault("find_return", "unavailable")
        with self.assertRaises(VerificationUnavailable):
            self.verifier.find_return(ALICE, "op_1")
        self.fault("find_return", "stale")
        self.assertIsNone(self.verifier.find_return(ALICE, "op_1"))
        self.fault("order_evidence", "stale")
        self.assertFalse(self.reader.order_evidence(ALICE, "ord_1001").return_exists)
        self.assertTrue(self.reader.order_evidence(ALICE, "ord_1001").return_exists)
        self.assertEqual(self.verifier.find_return(ALICE, "op_1").operation_key, "op_1")

    def test_provider_down_is_safe_pre_dispatch_and_restart_keeps_committed_effects(self):
        self.fault("create_return", "commit_then_timeout")
        with self.assertRaises(AmbiguousOutcome):
            self.writer.create_return(ALICE, request())
        self.stop_provider()
        with self.assertRaises(SafePreDispatchFailure):
            self.writer.create_return(ALICE, request("ord_1004", "op_2"))
        with self.assertRaises(VerificationUnavailable):
            self.verifier.find_return(ALICE, "op_1")
        self.start_provider()
        self.assertEqual(self.verifier.find_return(ALICE, "op_1").order_id, "ord_1001")
        self.assertEqual(len(self.provider_returns()), 1)

    def test_provider_creates_its_database_directory(self):
        from gateway.commerce.fake_provider import ProviderDB
        with TemporaryDirectory() as directory:
            db = ProviderDB(f"{directory}/fresh/fake-provider.db")
            db.conn.close()

    def test_null_evidence_is_invalid_not_absent(self):
        spec = ConnectorConfig(id="oms", kind="http", provider="OMS", roles=("read", "verify"),
                               settings={"base_url": "https://oms.example", "lookup_by_operation": True},
                               credential_ref="TOKEN")
        connector = HttpCommerceConnector(spec, "t", transport=httpx.MockTransport(
            lambda request: httpx.Response(200, content=b"null", headers={"content-type": "application/json"})))
        self.addCleanup(connector.close)
        for call in (lambda: connector.find_return(ALICE, "op_1"), lambda: connector.get_order(ALICE, "ord_1001"),
                     lambda: connector.order_evidence(ALICE, "ord_1001")):
            with self.assertRaises(InvalidEvidence):
                call()

    def test_http_connector_refuses_unsafe_configuration(self):
        for settings, credential in (({"base_url": "http://oms.example"}, "t"), ({}, "t"),
                                     ({"base_url": "https://oms.example", "idempotent_writes": "false"}, "t"),
                                     ({"base_url": "https://oms.example", "timeout_ms": 0}, "t")):
            spec = {"id": "oms", "kind": "http", "provider": "OMS", "roles": ["read"], "settings": settings,
                    "credential_ref": "TOKEN"}
            profile = {"tenant_id": "acme", "display_name": "Acme", "environment": "live", "currency": "USD",
                       "capabilities": ["orders.track"], "connectors": [spec], "bindings": {"read": "oms"}}
            with self.subTest(settings=settings), self.assertRaises(ConnectorConfigError):
                ConnectorRegistry.from_profile(profile, {"http": http_factory}, credentials={"TOKEN": credential}.get)
        writer = {"id": "hook", "kind": "http", "provider": "Zapier", "roles": ["write", "verify"],
                  "settings": {"base_url": "https://hooks.example"}, "credential_ref": "TOKEN"}
        profile = {"tenant_id": "acme", "display_name": "Acme", "environment": "live", "currency": "USD", "capabilities": ["returns.create"],
                   "connectors": [writer], "bindings": {"read": "hook", "write": "hook", "verify": "hook"}}
        with self.assertRaises(ConnectorConfigError):
            ConnectorRegistry.from_profile(profile, {"http": http_factory}, credentials={"TOKEN": "t"}.get)


if __name__ == "__main__":
    main()
