"""Per-company analytics come from the persisted ledger and label fixture traffic as such."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from uuid import uuid4

from fastapi.testclient import TestClient

from gateway.analytics import percentiles, summarize
from gateway.app import create_app
from gateway.engine import Engine

AGENT = {"Authorization": "Bearer demo-agent-key"}
OTHER = {"Authorization": "Bearer demo-other-agent-key"}
OPERATOR = {"Authorization": "Bearer demo-operator-key"}
VIEWER = {"Authorization": "Bearer demo-viewer-key"}


class AnalyticsApiTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.client = TestClient(create_app(db_path=str(Path(temp.name) / "a.db")))
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def submit(self, capability, data, headers=AGENT):
        response = self.client.post("/v1/intents", headers={**headers, "Idempotency-Key": str(uuid4())},
                                    json={"capability": capability, "input": data,
                                          "constraints": {"max_fee_cents": 0}})
        return response.json()

    def analytics(self, headers=OPERATOR, **params):
        return self.client.get("/v1/analytics", headers=headers, params=params)

    def test_a_journey_mix_is_reported_from_the_ledger(self):
        self.submit("products.search", {"query": "serum"})
        self.submit("orders.track", {"order_id": "ord_1001"})
        self.submit("orders.track", {"order_id": "ord_1001"})
        self.submit("returns.create", {})
        self.submit("orders.track", {"order_id": "ord_1003"})
        pending = self.submit("returns.create", {"order_id": "ord_1001", "reason": "Wrong item"})
        approved = self.client.post(f"/v1/intents/{pending['id']}/approval", headers=OPERATOR,
                                    json={"decision": "approve", "plan_hash": pending["approval"]["plan_hash"]})
        self.assertEqual(approved.json()["status"], "succeeded", approved.text)
        self.submit("products.search", {"query": "x"}, headers=OTHER)

        report = self.analytics().json()
        self.assertEqual((report["environment"], report["traffic_class"]), ("mock", "fixture"))
        requests = report["requests"]
        self.assertEqual(requests["total"], 6)
        self.assertEqual(requests["by_status"], {"succeeded": 4, "needs_input": 1, "denied": 1})
        self.assertEqual(requests["fulfilled_rate"], round(4 / 6, 4))
        capabilities = {c["capability"]: c for c in report["by_capability"]}
        self.assertEqual(capabilities["orders.track"]["total"], 3)
        self.assertEqual(capabilities["returns.create"]["time_to_outcome"]["count"], 2)
        self.assertEqual([a["principal_id"] for a in report["by_agent"]], ["agent_alice"])
        self.assertTrue(report["reasons"]["denied"])
        self.assertEqual(report["approvals"]["decided"], 1)
        self.assertIsNotNone(report["approvals"]["wait"]["p50_seconds"])
        self.assertEqual(report["cache"]["hits"], 1)
        self.assertEqual(report["provider"]["unresolved_operations"], 0)
        self.assertEqual(sum(d["total"] for d in report["daily"]), 6)
        self.assertEqual(self.analytics(headers=VIEWER).status_code, 200)

    def test_only_operators_read_analytics_within_bounds(self):
        self.assertEqual(self.analytics(headers=AGENT).status_code, 403)
        self.assertEqual(self.client.get("/v1/analytics").status_code, 401)
        self.assertEqual(self.analytics(days=0).status_code, 422)
        self.assertEqual(self.analytics(days=91).status_code, 422)
        self.assertEqual(self.analytics(days=1).json()["window_days"], 1)

    def test_tenants_see_only_their_own_traffic(self):
        self.submit("products.search", {"query": "x"}, headers=OTHER)
        self.assertEqual(self.analytics().json()["requests"]["total"], 0)


class SummaryTests(TestCase):
    def test_percentiles_use_nearest_rank(self):
        self.assertEqual(percentiles([]), {"count": 0, "p50_seconds": None, "p95_seconds": None})
        self.assertEqual(percentiles([float(n) for n in range(1, 21)]),
                         {"count": 20, "p50_seconds": 10.0, "p95_seconds": 19.0})

    def test_worker_settled_operations_count_as_the_outcome_settle_would_give(self):
        now = datetime(2026, 11, 16, tzinfo=timezone.utc)
        at, later = now.isoformat(), (now + timedelta(seconds=30)).isoformat()

        def intent(i, state, error=None):
            return {"id": i, "principal_id": "a", "capability": "returns.create", "status": "verification_pending",
                    "created_at": at, "error_code": "operation_in_progress", "operation_state": state,
                    "operation_error": error, "operation_updated_at": later}
        rows = {"intents": [intent("i1", "verified"), intent("i2", "unknown"), intent("i3", "aborted", "policy_changed"),
                            intent("i4", "failed", "provider_throttled")],
                "events": [{"intent_id": "i1", "type": "intent.received", "created_at": at},
                           {"intent_id": "i1", "type": "approval.granted", "created_at": at}], "operations": []}
        report = summarize(rows, days=30, environment="sandbox", now=now, settle=Engine.settled_outcome)
        self.assertEqual(report["requests"]["by_status"],
                         {"succeeded": 1, "verification_pending": 1, "denied": 1, "failed": 1})
        self.assertEqual(report["reasons"], {"denied": [{"code": "policy_changed", "count": 1}],
                                             "failed": [{"code": "provider_throttled", "count": 1}]})
        self.assertEqual(report["by_capability"][0]["time_to_outcome"]["p95_seconds"], 30.0)
        unsettled = summarize(rows, days=30, environment="sandbox", now=now)["requests"]["by_status"]
        self.assertEqual(unsettled, {"verification_pending": 4})

    def test_time_to_outcome_starts_before_the_provider_reads(self):
        now = datetime(2026, 11, 16, tzinfo=timezone.utc)
        rows = {"intents": [{"id": "i1", "principal_id": "a", "capability": "orders.track", "status": "succeeded",
                             "created_at": now.isoformat()}],
                "events": [{"intent_id": "i1", "type": "intent.received", "created_at": now.isoformat(),
                            "started_at": (now - timedelta(seconds=2)).isoformat()},
                           {"intent_id": "i1", "type": "intent.succeeded",
                            "created_at": (now + timedelta(seconds=1)).isoformat()}], "operations": []}
        report = summarize(rows, days=30, environment="sandbox", now=now)
        self.assertEqual(report["by_capability"][0]["time_to_outcome"]["p50_seconds"], 3.0)

    def test_unresolved_operations_report_their_age(self):
        now = datetime(2026, 11, 16, tzinfo=timezone.utc)
        rows = {"intents": [], "events": [], "operations": [
            {"state": "unknown", "created_at": (now - timedelta(minutes=5)).isoformat()},
            {"state": "verified", "created_at": (now - timedelta(days=2)).isoformat()}]}
        provider = summarize(rows, days=30, environment="sandbox", now=now)["provider"]
        self.assertEqual((provider["unresolved_operations"], provider["oldest_unresolved_seconds"]), (1, 300.0))
        self.assertEqual(summarize(rows, days=30, environment="live", now=now)["traffic_class"], "live")


if __name__ == "__main__":
    main()
