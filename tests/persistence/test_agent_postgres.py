"""Company-agent requests, continuation keys and intake decisions on the PostgreSQL ledger (migrations 0010 and
0011): they survive a gateway restart, stay out of the SQLite file, are isolated by tenant under RLS, keep
request-key and continuation-key idempotency, and one request is serialized across gateway processes."""
from dataclasses import replace
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from uuid import uuid4

from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.auth import DEMO_PRINCIPALS
from gateway.config import Settings
from tests.persistence.support import PostgresTestCase, psycopg, requires_postgres

if psycopg is not None:
    from gateway.agent.postgres import PostgresAgentStore
    from gateway.persistence.ledger import create_pool
    from gateway.persistence.migrate import migrate

AGENT = {"Authorization": "Bearer demo-agent-key"}
OTHER = {"Authorization": "Bearer demo-other-agent-key"}
OPERATOR = {"Authorization": "Bearer demo-operator-key"}
ALICE = DEMO_PRINCIPALS["demo-agent-key"]


def nl(text):
    return {"outcome": {"kind": "natural_language", "text": text}, "constraints": {}}


@requires_postgres
class AgentRequestsPostgresTests(PostgresTestCase):
    def setUp(self):
        super().setUp()
        migrate(self.owner_url)
        self.grant_app_role()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.fixture_path = str(Path(directory.name) / "fixture.sqlite3")
        self.start()

    def start(self):
        settings = Settings(db_path=self.fixture_path, database_url=self.app_url,
                            migration_database_url=self.owner_url, worker_poll_seconds=0)
        self.app = create_app(settings=settings)
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def restart(self):
        self.client.__exit__(None, None, None)
        self.start()

    def submit(self, body, key=None, headers=AGENT):
        response = self.client.post("/v1/agent/requests", headers={**headers, "Idempotency-Key": key or uuid4().hex},
                                    json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def rows(self, sql, params=()):
        with self.owner() as conn:
            return conn.execute(sql, params).fetchall()

    def test_requests_and_continuations_persist_in_postgres_across_a_restart(self):
        first = self.submit(nl("I want to return order ord_1001"), key="req-1")
        self.assertEqual(first["status"], "needs_input")
        self.assertEqual(self.submit(nl("I want to return order ord_1001"), key="req-1")["id"], first["id"])
        replay = self.client.post("/v1/agent/requests", headers={**AGENT, "Idempotency-Key": "req-1"},
                                  json=nl("Track order ord_1001"))
        self.assertEqual((replay.status_code, replay.json()["detail"]["code"]), (409, "request_key_conflict"))
        body = {"revision": 1, "answers": {"reason": "Wrong size"}}
        path = f"/v1/agent/requests/{first['id']}/continuations"
        out = self.client.post(path, headers={**AGENT, "Idempotency-Key": "c1"}, json=body).json()
        self.assertEqual(out["revision"], 2)
        self.restart()
        self.assertEqual(self.client.post(path, headers={**AGENT, "Idempotency-Key": "c1"}, json=body).json()["revision"], 2)
        view = self.client.get(f"/v1/agent/requests/{first['id']}", headers=AGENT).json()
        self.assertEqual((view["id"], view["revision"]), (first["id"], 2))
        self.assertEqual(self.rows("SELECT tenant_id, principal_id, customer_id, request_key FROM agent_requests"),
                         [("maison_demo", "agent_alice", "cus_alice", "req-1")])
        self.assertEqual(self.rows("SELECT continuation_key, revision FROM agent_continuations"), [("c1", 2)])
        with sqlite3.connect(self.fixture_path) as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertFalse(tables & {"agent_requests", "agent_continuations", "intake_decisions"})

    def test_nul_characters_are_rejected_before_storage(self):
        bad = self.client.post("/v1/agent/requests", headers={**AGENT, "Idempotency-Key": "nul"},
                               json=nl("return order ord_1001\x00"))
        self.assertEqual(bad.status_code, 422, bad.text)
        first = self.submit(nl("I want to return order ord_1001"))
        bad = self.client.post(f"/v1/agent/requests/{first['id']}/continuations",
                               headers={**AGENT, "Idempotency-Key": "c-nul"},
                               json={"revision": 1, "answers": {"reason": "Wrong\x00size"}})
        self.assertEqual(bad.status_code, 422, bad.text)
        self.assertEqual(self.rows("SELECT count(*) FROM agent_requests"), [(1,)])

    def test_another_tenant_cannot_see_a_request_even_under_its_own_tenant(self):
        first = self.submit(nl("I want to return order ord_1001"))
        self.assertEqual(self.client.get(f"/v1/agent/requests/{first['id']}", headers=OTHER).status_code, 404)
        with psycopg.connect(self.app_url) as conn:
            conn.execute("SELECT set_config('app.tenant_id', 'other_demo', false)")
            self.assertEqual(conn.execute("SELECT count(*) FROM agent_requests").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT count(*) FROM intake_decisions").fetchone()[0], 0)
        mallory = PostgresAgentStore(self.app.state.engine.store.pool)
        self.addCleanup(mallory.close)
        self.assertIsNone(mallory.load(replace(ALICE, principal_id="agent_mallory"), first["id"]))
        self.assertIsNone(mallory.load(replace(ALICE, customer_id="cus_mallory"), first["id"]))
        self.assertIsNotNone(mallory.load(ALICE, first["id"]))

    def test_intake_decisions_are_recorded_in_postgres_and_append_only(self):
        self.submit(nl("I want to return order ord_1001"))
        listed = self.client.get("/v1/intake/decisions", headers=OPERATOR)
        self.assertEqual(listed.status_code, 200, listed.text)
        decisions = listed.json()["decisions"]
        self.assertEqual([d["decision"] for d in decisions], ["needs_input"])
        self.assertIsInstance(decisions[0]["capabilities"], list)
        self.assertEqual(self.rows("SELECT tenant_id, decision FROM intake_decisions"),
                         [("maison_demo", "needs_input")])
        with psycopg.connect(self.app_url) as conn:
            conn.execute("SELECT set_config('app.tenant_id', 'maison_demo', false)")
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                conn.execute("DELETE FROM intake_decisions")

    def test_one_request_is_serialized_across_processes(self):
        first = self.submit(nl("I want to return order ord_1001"))
        stores = [PostgresAgentStore(create_pool(self.app_url, max_size=2)) for _ in range(2)]
        for store in stores:
            self.addCleanup(store.pool.close)
            self.addCleanup(store.close)
        held, released, order = threading.Event(), threading.Event(), []

        def holder():
            with stores[0].request_lock(ALICE, first["id"]):
                held.set()
                released.wait(5)
                order.append("first")
        thread = threading.Thread(target=holder)
        thread.start()
        held.wait(5)
        timer = threading.Timer(0.5, released.set)
        timer.start()
        start = time.monotonic()
        with stores[1].request_lock(ALICE, first["id"]):
            order.append("second")
        thread.join()
        self.assertEqual(order, ["first", "second"])
        self.assertGreaterEqual(time.monotonic() - start, 0.4)
        with stores[1].request_lock(ALICE, "areq_other"):
            pass

    def test_rollback_is_refused_while_records_exist(self):
        self.submit(nl("I want to return order ord_1001"))
        self.client.__exit__(None, None, None)
        with self.assertRaises(psycopg.errors.RaiseException):
            migrate(self.owner_url, target=10)
        with self.assertRaises(psycopg.errors.RaiseException):
            migrate(self.owner_url, target=9)
        self.start()
