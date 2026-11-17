"""/v1/analytics reads the PostgreSQL ledger the same way it reads SQLite, under tenant RLS."""
from pathlib import Path
import tempfile
from uuid import uuid4

from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.config import Settings
from tests.persistence.support import PostgresTestCase, psycopg, requires_postgres

if psycopg is not None:
    from gateway.persistence.migrate import migrate

AGENT = {"Authorization": "Bearer demo-agent-key"}
OTHER = {"Authorization": "Bearer demo-other-agent-key"}
OPERATOR = {"Authorization": "Bearer demo-operator-key"}


@requires_postgres
class AnalyticsPostgresTests(PostgresTestCase):
    def setUp(self):
        super().setUp()
        migrate(self.owner_url)
        self.grant_app_role()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings = Settings(db_path=str(Path(directory.name) / "fixture.sqlite3"), database_url=self.app_url,
                            migration_database_url=self.owner_url, worker_poll_seconds=0)
        self.client = TestClient(create_app(settings=settings))
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def submit(self, capability, data, headers=AGENT):
        return self.client.post("/v1/intents", headers={**headers, "Idempotency-Key": str(uuid4())},
                                json={"capability": capability, "input": data,
                                      "constraints": {"max_fee_cents": 0}}).json()

    def test_the_ledger_mix_is_reported_per_tenant(self):
        self.submit("products.search", {"query": "serum"})
        self.submit("orders.track", {"order_id": "ord_1001"})
        self.submit("orders.track", {"order_id": "ord_1001"})
        self.submit("returns.create", {})
        self.submit("orders.track", {"order_id": "ord_1003"})
        pending = self.submit("returns.create", {"order_id": "ord_1001", "reason": "Wrong item"})
        self.client.post(f"/v1/intents/{pending['id']}/approval", headers=OPERATOR,
                         json={"decision": "deny", "plan_hash": pending["approval"]["plan_hash"]})
        self.submit("products.search", {"query": "x"}, headers=OTHER)
        report = self.client.get("/v1/analytics", headers=OPERATOR).json()
        self.assertEqual(report["requests"]["total"], 6)
        self.assertEqual(report["requests"]["by_status"], {"succeeded": 3, "needs_input": 1, "denied": 2})
        self.assertEqual(report["cache"]["hits"], 1)
        self.assertEqual(report["approvals"]["decided"], 1)
        self.assertEqual([a["principal_id"] for a in report["by_agent"]], ["agent_alice"])
        self.assertEqual(report["traffic_class"], "fixture")
