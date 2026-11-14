"""Request correlation and redacted structured access logs."""
import json
import logging
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import sqlite3

from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.config import Settings
from gateway.db import Store
from gateway.observability import JsonFormatter, redact

AGENT = {"Authorization": "Bearer demo-agent-key"}
OPERATOR = {"Authorization": "Bearer demo-operator-key"}


class ObservabilityTests(TestCase):
    def setUp(self):
        client = TestClient(create_app(settings=Settings(db_path=":memory:")))
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        self.client = client

    def test_request_id_is_generated_or_safely_propagated(self):
        generated = self.client.get("/healthz").headers["X-Request-ID"]
        self.assertRegex(generated, r"^req_[0-9a-f]{32}$")
        echoed = self.client.get("/healthz", headers={"X-Request-ID": "agent-retry:42"})
        self.assertEqual(echoed.headers["X-Request-ID"], "agent-retry:42")
        for unsafe in ("x" * 65, "bad id", "id\u00e9"):
            with self.subTest(unsafe=unsafe):
                replaced = self.client.get("/healthz", headers={"X-Request-ID": unsafe.encode()})
                self.assertRegex(replaced.headers["X-Request-ID"], r"^req_[0-9a-f]{32}$")

    def test_rejections_before_routing_still_carry_a_request_id(self):
        response = self.client.post("/v1/intents", headers={**AGENT, "Idempotency-Key": "k"},
                                    content=b"x" * 20_000)
        self.assertEqual(response.status_code, 413)
        self.assertIn("X-Request-ID", response.headers)

    def test_unhandled_errors_return_a_correlatable_500(self):
        app = create_app(settings=Settings(db_path=":memory:"))

        @app.get("/boom")
        def boom():
            raise RuntimeError("unexpected")

        with TestClient(app, raise_server_exceptions=False) as client, \
                self.assertLogs("gateway.access", "INFO") as captured:
            response = client.get("/boom")
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()["detail"]["code"], "internal_error")
        self.assertEqual(captured.records[-1].request_id, response.headers["X-Request-ID"])
        self.assertEqual(captured.records[-1].status, 500)

    def test_intent_events_record_the_request_that_caused_them(self):
        created = self.client.post("/v1/intents",
                                   headers={**AGENT, "Idempotency-Key": "trace-1", "X-Request-ID": "agent-call-1"},
                                   json={"capability": "returns.create",
                                         "input": {"order_id": "ord_1001", "reason": "Wrong size"}}).json()
        approved = self.client.post(f"/v1/intents/{created['id']}/approval",
                                    headers={**OPERATOR, "X-Request-ID": "operator-call-1"},
                                    json={"decision": "approve", "plan_hash": created["approval"]["plan_hash"]})
        self.assertEqual(approved.json()["status"], "succeeded", approved.text)
        by_request = {}
        for event in approved.json()["events"]:
            by_request.setdefault(event["request_id"], []).append(event["type"])
        self.assertEqual(set(by_request), {"agent-call-1", "operator-call-1"})
        self.assertEqual(by_request["agent-call-1"][0], "intent.received")
        self.assertIn("approval.granted", by_request["operator-call-1"])
        self.assertIn("operation.verified", by_request["operator-call-1"])

    def test_an_existing_demo_database_gains_the_event_request_id_column(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "old.db"
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT NOT NULL, "
                         "intent_id TEXT NOT NULL, type TEXT NOT NULL, created_at TEXT NOT NULL, data TEXT NOT NULL)")
        Store(str(path)).close()
        with closing(sqlite3.connect(path)) as conn:
            self.assertIn("request_id", [row[1] for row in conn.execute("PRAGMA table_info(events)")])

    def test_access_log_is_structured_correlated_and_redacted(self):
        with self.assertLogs("gateway.access", "INFO") as captured:
            response = self.client.post(
                "/v1/intents?token=leak", headers={**AGENT, "Idempotency-Key": "log-check"},
                json={"capability": "returns.create",
                      "input": {"order_id": "ord_1001", "reason": "Private reason"}})
        self.assertEqual(response.status_code, 200, response.text)
        line = JsonFormatter().format(captured.records[-1])
        entry = json.loads(line)
        self.assertEqual(entry["request_id"], response.headers["X-Request-ID"])
        self.assertEqual((entry["method"], entry["route"], entry["status"]), ("POST", "/v1/intents", 200))
        self.assertEqual((entry["tenant_id"], entry["principal_id"]), ("maison_demo", "agent_alice"))
        for secret in ("demo-agent-key", "Private reason", "leak", "ord_1001"):
            self.assertNotIn(secret, line)

    def test_unauthenticated_requests_are_logged_without_identity(self):
        with self.assertLogs("gateway.access", "INFO") as captured:
            self.client.get("/v1/capabilities", headers={"Authorization": "Bearer stolen-guess"})
        entry = json.loads(JsonFormatter().format(captured.records[-1]))
        self.assertEqual((entry["status"], entry["tenant_id"]), (401, None))
        self.assertNotIn("stolen-guess", json.dumps(entry))

    def test_redact_masks_credential_like_keys_recursively(self):
        record = logging.makeLogRecord({"msg": "x", "detail": {"api_key": "k", "nested": [{"Authorization": "b"}],
                                                                  "plan_hash": "ok"}})
        entry = json.loads(JsonFormatter().format(record))
        self.assertEqual(entry["detail"], {"api_key": "[redacted]", "nested": [{"Authorization": "[redacted]"}],
                                           "plan_hash": "ok"})
        self.assertEqual(redact({"password": "p", "id": 1}), {"password": "[redacted]", "id": 1})
