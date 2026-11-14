"""Shared request limits: tenant isolation, backpressure and limiter outages."""
from unittest import TestCase
from uuid import uuid4

from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.config import Settings
from gateway.limits import LimiterUnavailable

AGENT = {"Authorization": "Bearer demo-agent-key"}
OPERATOR = {"Authorization": "Bearer demo-operator-key"}
OTHER_TENANT = {"Authorization": "Bearer demo-other-agent-key"}


class UnavailableBackend:
    def hit(self, key, limit, window):
        raise LimiterUnavailable("limit store unreachable")


class LimitTests(TestCase):
    def client_for(self, **settings):
        app = create_app(settings=Settings(db_path=":memory:", **settings))
        client = TestClient(app)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        return app, client

    @staticmethod
    def submit_return(client):
        return client.post("/v1/intents", headers={**AGENT, "Idempotency-Key": str(uuid4())},
                           json={"capability": "returns.create",
                                 "input": {"order_id": "ord_1001", "reason": "Wrong item"},
                                 "constraints": {"max_fee_cents": 0}})

    def test_noisy_tenant_exhausts_only_its_own_budget(self):
        _, client = self.client_for(limit_tenant_per_minute=3)
        for _ in range(3):
            self.assertEqual(client.get("/v1/capabilities", headers=AGENT).status_code, 200)
        blocked = client.get("/v1/metrics", headers=OPERATOR)
        self.assertEqual(blocked.status_code, 429, blocked.text)
        self.assertEqual(blocked.json()["detail"]["code"], "rate_limited")
        self.assertTrue(1 <= int(blocked.headers["Retry-After"]) <= 61)
        self.assertEqual(client.get("/v1/capabilities", headers=OTHER_TENANT).status_code, 200)

    def test_principal_rejections_do_not_spend_the_tenant_budget(self):
        _, client = self.client_for(rate_limit_per_minute=2, limit_tenant_per_minute=3)
        statuses = [client.get("/v1/capabilities", headers=AGENT).status_code for _ in range(5)]
        self.assertEqual(statuses, [200, 200, 429, 429, 429])
        self.assertEqual(client.get("/v1/metrics", headers=OPERATOR).status_code, 200)

    def test_limiter_outage_fails_writes_closed_and_keeps_reads_and_investigation(self):
        app, client = self.client_for()
        accepted = self.submit_return(client).json()
        app.state.limiter.backend = UnavailableBackend()
        with self.assertLogs("gateway.limits", "WARNING") as warned:
            refused = self.submit_return(client)
        self.assertEqual(refused.status_code, 503, refused.text)
        self.assertEqual(refused.json()["detail"]["code"], "limiter_unavailable")
        self.assertIn("Retry-After", refused.headers)
        self.assertEqual(warned.records[0].getMessage(), "limiter unavailable; rejecting write")
        with self.assertLogs("gateway.limits", "WARNING"):
            self.assertEqual(client.patch("/v1/policies", headers=OPERATOR,
                                          json={"version": 1, "require_return_approval": False}).status_code, 503)
            listed = client.get("/v1/intents", headers=OPERATOR)
            fetched = client.get(f"/v1/intents/{accepted['id']}", headers=AGENT)
            investigation = client.post("/v1/intents/int_missing/reconcile", headers=OPERATOR)
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual([i["id"] for i in listed.json()["items"]], [accepted["id"]])
        self.assertEqual(fetched.status_code, 200, fetched.text)
        self.assertEqual(investigation.status_code, 404, investigation.text)

    def test_in_flight_writes_are_bounded_per_tenant(self):
        app, client = self.client_for(limit_max_inflight_writes=1)
        limiter = app.state.limiter
        from gateway.auth import DEMO_PRINCIPALS
        with limiter.write_slot(DEMO_PRINCIPALS["demo-operator-key"]):
            busy = self.submit_return(client)
            self.assertEqual(busy.status_code, 429, busy.text)
            self.assertEqual(busy.json()["detail"]["code"], "write_concurrency_exceeded")
            self.assertEqual(client.get("/v1/capabilities", headers=AGENT).status_code, 200)
        self.assertEqual(self.submit_return(client).status_code, 200)
        self.assertEqual(limiter.inflight_writes("maison_demo"), 0)

    def test_limits_must_be_positive(self):
        with self.assertRaises(ValueError):
            create_app(settings=Settings(db_path=":memory:", limit_max_inflight_writes=0))
