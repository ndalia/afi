"""F-06/F-07: why a company's connector was refused gets its own stable code, on reads and writes.

A bad, expired or under-scoped connector credential, and provider throttling, are each named; none
retries a write, and no error carries the credential. Writes are counted at the provider itself.
"""
import json
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.auth import DEMO_PRINCIPALS
from gateway.commerce import (ACCESS_CODES, CommerceContext, ConnectorRegistry, KnownRejection, ReturnRequest,
                              VerificationUnavailable)
from gateway.commerce.demo import demo_profile
from gateway.commerce.http_connector import HttpCommerceConnector
from gateway.company import ConnectorConfig
from gateway.config import Settings
from gateway.db import utcnow
from gateway.models import IntentRequest
from gateway.workers.ports import DispatchResult
from gateway.workflows.lifecycle import State
from gateway.workflows.retry import Outcome

from persistence.support import PostgresTestCase, requires_postgres
from recovery.harness import Gateway

AGENT = DEMO_PRINCIPALS["demo-agent-key"]
OPERATOR = {"Authorization": "Bearer demo-operator-key"}
SECRET = "test-oms-credential-must-not-echo"
CTX = CommerceContext("maison_demo", AGENT.customer_id)
SPEC = ConnectorConfig(id="oms", kind="http", provider="OMS", roles=("read", "write", "verify"),
                       settings={"base_url": "https://oms.example", "idempotent_writes": True,
                                 "lookup_by_operation": True, "absence_authoritative_after_seconds": 0},
                       credential_ref="OMS_TOKEN")
REFUSALS = {
    "bad credential": (httpx.Response(401, json={"code": "invalid_credentials", "token": SECRET},
                                      headers={"WWW-Authenticate": 'Bearer error="invalid_token"'}),
                       "authorization_required"),
    "expired credential": (httpx.Response(401, json={"code": "token_expired"}), "reauthorization_required"),
    "expired per RFC 6750": (httpx.Response(401, headers={
        "WWW-Authenticate": 'Bearer error="invalid_token", error_description="The access token expired"'}),
        "reauthorization_required"),
    "missing scope": (httpx.Response(403, json={"code": "insufficient_scope", "required_scope": "returns:write"}),
                      "insufficient_scope"),
    "throttled": (httpx.Response(429, json={"code": "provider_throttled"}, headers={"Retry-After": "30"}),
                  "provider_throttled"),
}


class Provider:
    """The company's HTTP API behind MockTransport: it answers reads and counts every write it receives."""

    def __init__(self, evidence=None, write=None):
        self.evidence, self.write = evidence, write
        self.writes_received, self.authorizations = 0, set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.authorizations.add(request.headers.get("authorization"))
        if request.method == "POST" and request.url.path == "/v1/returns":
            self.writes_received += 1
            if self.write is not None:
                return self.write
            body = json.loads(request.content)
            return httpx.Response(201, json={**body, "return_id": "ret_1", "status": "created",
                                             "operation_key": request.headers["idempotency-key"]})
        if request.url.path.endswith("/evidence"):
            if self.evidence is not None:
                return self.evidence
            return httpx.Response(200, json={"order_id": "ord_1001", "customer_id": AGENT.customer_id,
                                             "status": "delivered", "delivered_at": utcnow(), "return_exists": False,
                                             "as_of": utcnow(), "source": "oms"})
        return httpx.Response(404)


def connector(provider: Provider) -> HttpCommerceConnector:
    return HttpCommerceConnector(SPEC, SECRET, transport=httpx.MockTransport(provider))


def return_request(key="op_1") -> ReturnRequest:
    return ReturnRequest(order_id="ord_1001", reason="Wrong item", fee_cents=0, currency="USD", operation_key=key)


class ConnectorClassificationTests(TestCase):
    def test_each_read_refusal_has_its_own_code_without_the_credential(self):
        for case, (response, code) in REFUSALS.items():
            with self.subTest(case):
                with self.assertRaises(VerificationUnavailable) as raised:
                    connector(Provider(evidence=response)).order_evidence(CTX, "ord_1001")
                self.assertEqual(raised.exception.code, code)
                self.assertNotIn(SECRET, repr(raised.exception) + str(vars(raised.exception)))
        with self.assertRaises(VerificationUnavailable) as raised:
            connector(Provider(evidence=httpx.Response(503))).order_evidence(CTX, "ord_1001")
        self.assertNotIn(raised.exception.code, ACCESS_CODES)

    def test_each_write_refusal_has_its_own_code_and_is_sent_once(self):
        for case, (response, code) in REFUSALS.items():
            with self.subTest(case):
                provider = Provider(write=response)
                with self.assertRaises(KnownRejection) as raised:
                    connector(provider).create_return(CTX, return_request())
                self.assertEqual((raised.exception.code, provider.writes_received), (code, 1))
                self.assertNotIn(SECRET, repr(raised.exception) + str(vars(raised.exception)))

    def test_retry_after_is_kept_only_as_bounded_seconds(self):
        for header, seconds in (("30", 30), ("99999999", 86_400), ("Wed, 21 Oct 2026 07:28:00 GMT", None), ("-1", None), ("²", None)):
            with self.subTest(header):
                provider = Provider(write=httpx.Response(429, headers=[(b"Retry-After", header.encode("latin-1"))]))
                with self.assertRaises(KnownRejection) as raised:
                    connector(provider).create_return(CTX, return_request())
                self.assertEqual(raised.exception.retry_after_seconds, seconds)

    def test_a_provider_body_cannot_claim_an_access_code_under_another_status(self):
        for status in (400, 409, 422):
            for body_code in sorted(ACCESS_CODES):
                with self.subTest(status=status, code=body_code):
                    provider = Provider(write=httpx.Response(status, json={"code": body_code}))
                    with self.assertRaises(KnownRejection) as raised:
                        connector(provider).create_return(CTX, return_request())
                    self.assertEqual(raised.exception.code, "provider_rejected")
        provider = Provider(write=httpx.Response(409, json={"code": "return_exists"}))
        with self.assertRaises(KnownRejection) as raised:
            connector(provider).create_return(CTX, return_request())
        self.assertEqual(raised.exception.code, "return_exists")

    def test_the_worker_keeps_the_access_code_and_never_resends(self):
        for code in sorted(ACCESS_CODES):
            with self.subTest(code):
                gw = Gateway()
                sent = []

                def refuse(operation):
                    sent.append(operation.operation_key)
                    return DispatchResult(Outcome.KNOWN_REJECTION, error_class=code)

                gw.provider.dispatch = refuse
                operation = gw.enqueue()
                gw.drain()
                row = gw.get(operation)
                self.assertEqual((row.state, row.last_error_class), (State.FAILED, code))
                self.assertEqual(len(sent), 1)
                self.assertEqual(gw.provider.writes, 0)

    def test_a_business_rejection_still_records_provider_rejected(self):
        gw = Gateway({"dispatch_script": ["reject"]})
        operation = gw.enqueue()
        gw.drain()
        self.assertEqual(gw.get(operation).last_error_class, "provider_rejected")


class EngineAccessErrorTests(TestCase):
    """SQLite demo: the engine writes inline after approval, through the HTTP connector."""

    def setUp(self):
        self.app = create_app(settings=Settings(db_path=":memory:"))
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def bind(self, provider: Provider):
        profile = {**demo_profile("maison_demo"), "environment": "sandbox", "connectors": [{
            "id": SPEC.id, "kind": "http", "provider": SPEC.provider, "roles": list(SPEC.roles),
            "settings": SPEC.settings, "credential_ref": SPEC.credential_ref}],
            "bindings": {"read": "oms", "write": "oms", "verify": "oms"}}
        self.app.state.engine.registry = ConnectorRegistry.from_profile(
            profile, {"http": lambda spec, credential: HttpCommerceConnector(
                spec, credential, transport=httpx.MockTransport(provider))},
            credentials={"OMS_TOKEN": SECRET}.get)

    def create(self, capability="returns.create"):
        req = IntentRequest(capability=capability, input={"order_id": "ord_1001", "reason": "Wrong item"}
                            if capability == "returns.create" else {"order_id": "ord_1001"},
                            constraints={"max_fee_cents": 0})
        return self.app.state.engine.create(AGENT, req, str(uuid4()))

    def approve(self, intent):
        return self.client.post(f"/v1/intents/{intent['id']}/approval", headers=OPERATOR,
                                json={"decision": "approve", "plan_hash": intent["approval"]["plan_hash"]})

    def test_a_refused_read_plans_nothing_and_names_why(self):
        for capability in ("orders.track", "returns.create"):
            for case, (response, code) in REFUSALS.items():
                with self.subTest(capability=capability, case=case):
                    provider = Provider(evidence=response)
                    self.bind(provider)
                    with self.assertRaises(Exception) as raised:
                        self.create(capability)
                    error = raised.exception
                    self.assertEqual((error.status_code, error.detail["code"]), (503, code))
                    self.assertNotIn(SECRET, json.dumps(error.detail) + json.dumps(error.headers or {}))
                    self.assertEqual(provider.writes_received, 0)
                    if code == "provider_throttled":
                        self.assertEqual(error.headers, {"Retry-After": "30"})

    def test_a_provider_outage_on_read_is_still_connector_unavailable(self):
        self.bind(Provider(evidence=httpx.Response(503)))
        with self.assertRaises(Exception) as raised:
            self.create()
        self.assertEqual(raised.exception.detail["code"], "connector_unavailable")

    def test_a_refused_write_fails_with_its_code_after_one_attempt(self):
        for case, (response, code) in REFUSALS.items():
            with self.subTest(case):
                provider = Provider(write=response)
                self.bind(provider)
                approved = self.approve(self.create())
                self.assertEqual(approved.status_code, 200, approved.text)
                body = approved.json()
                self.assertEqual((body["status"], body["error"]["code"]), ("failed", code))
                self.assertNotIn(SECRET, approved.text)
                # Approving again neither resends nor changes the outcome.
                again = self.approve(body)
                self.assertEqual(again.json()["error"]["code"], code)
                self.assertEqual(provider.writes_received, 1)

    def test_a_business_rejection_is_still_provider_conflict(self):
        provider = Provider(write=httpx.Response(409, json={"code": "provider_throttled"}))
        self.bind(provider)
        body = self.approve(self.create()).json()
        self.assertEqual((body["status"], body["error"]["code"]), ("failed", "provider_conflict"))
        self.assertEqual(provider.writes_received, 1)

    def test_the_throttled_write_records_retry_after_but_does_not_retry(self):
        provider = Provider(write=REFUSALS["throttled"][0])
        self.bind(provider)
        body = self.approve(self.create()).json()
        with self.app.state.store.tx() as conn:
            data = conn.execute("SELECT data FROM events WHERE intent_id=? AND type='operation.failed'",
                                (body["id"],)).fetchone()[0]
            state = conn.execute("SELECT state FROM operations WHERE intent_id=?", (body["id"],)).fetchone()[0]
        self.assertEqual(json.loads(data), {"code": "provider_throttled", "retry_after_seconds": 30})
        self.assertEqual((state, provider.writes_received), ("failed", 1))


@requires_postgres
class PostgresAccessErrorTests(PostgresTestCase):
    """PostgreSQL: the durable worker sends the write; the intent still reports the access code."""

    def setUp(self):
        super().setUp()
        import tempfile
        from pathlib import Path
        from gateway.persistence.migrate import migrate
        migrate(self.owner_url)
        self.grant_app_role()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings = Settings(db_path=str(Path(directory.name) / "fixture.sqlite3"), database_url=self.app_url,
                            migration_database_url=self.owner_url, worker_poll_seconds=0)
        self.app = create_app(settings=settings)
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.worker = self.app.state.worker

    def submit(self):
        response = self.client.post("/v1/intents", headers={"Authorization": "Bearer demo-agent-key",
                                                            "Idempotency-Key": str(uuid4())},
                                    json={"capability": "returns.create", "constraints": {"max_fee_cents": 0},
                                          "input": {"order_id": "ord_1001", "reason": "Wrong item"}})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_a_refused_write_reports_its_code_and_is_dispatched_once(self):
        writer = self.app.state.registry.tenant("maison_demo").writer("returns.create")
        for code in sorted(ACCESS_CODES):
            with self.subTest(code):
                intent = self.submit()
                approved = self.client.post(f"/v1/intents/{intent['id']}/approval", headers=OPERATOR,
                                            json={"decision": "approve", "plan_hash": intent["approval"]["plan_hash"]})
                self.assertEqual(approved.status_code, 200, approved.text)
                with patch.object(writer, "create_return", side_effect=KnownRejection("refused", code=code)) as sent:
                    self.worker.dispatch_once()
                    self.assertIsNone(self.worker.dispatch_once())
                    self.assertIsNone(self.worker.verify_once())
                self.assertEqual(sent.call_count, 1)
                body = self.client.get(f"/v1/intents/{intent['id']}",
                                       headers={"Authorization": "Bearer demo-agent-key"}).json()
                self.assertEqual((body["status"], body["error"]["code"]), ("failed", code))
                with self.owner() as conn:
                    row = conn.execute("SELECT state, last_error_class FROM operations WHERE intent_id = %s",
                                       (intent["id"],)).fetchone()
                self.assertEqual(row, ("failed", code))
        with self.app.state.store.tx() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM returns WHERE order_id='ord_1001'").fetchone()[0], 0)


class DocumentedExamplesTests(TestCase):
    def test_the_examples_match_the_engine(self):
        from pathlib import Path
        from gateway.engine import ACCESS_FAILURES, WRITE_NOT_SENT_AGAIN
        examples = json.loads((Path(__file__).parents[2] / "examples" / "connector-access-errors.json").read_text())
        self.assertEqual(set(examples["read_refused"]), ACCESS_CODES)
        for code, example in examples["read_refused"].items():
            self.assertEqual(example["body"]["detail"], {"code": code, "message": ACCESS_FAILURES[code]})
        for code, example in examples["write_refused"].items():
            self.assertEqual(example["error"], {"code": code, "message": ACCESS_FAILURES[code] + WRITE_NOT_SENT_AGAIN})
