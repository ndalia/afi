"""Connection records, check runs, events and lab runs on the PostgreSQL ledger (migration 0012): they survive a
gateway restart, stay out of the SQLite file, are isolated by tenant under RLS, and evidence is append-only."""
import importlib.util
import os
from pathlib import Path
import sqlite3
import tempfile
from unittest import mock

from fastapi import HTTPException
from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.auth import DEMO_PRINCIPALS
from gateway.config import Settings
from tests.persistence.support import PostgresTestCase, psycopg, requires_postgres

if psycopg is not None:
    from gateway.persistence.migrate import migrate

ROOT = Path(__file__).resolve().parents[2]
OPERATOR = {"Authorization": "Bearer demo-operator-key"}
TABLES = ("connection_records", "connection_check_runs", "connection_events", "lab_runs")


def lab_module():
    spec = importlib.util.spec_from_file_location("connection_lab", ROOT / "scripts" / "connection_lab.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@requires_postgres
class ConnectionRecordsPostgresTests(PostgresTestCase):
    def setUp(self):
        super().setUp()
        migrate(self.owner_url)
        self.grant_app_role()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        env = {"GATEWAY_DATABASE_URL": self.app_url, "GATEWAY_MIGRATION_DATABASE_URL": self.owner_url}
        with mock.patch.dict(os.environ, env):
            self.assertEqual(lab_module().main(["--out", str(self.tmp / "report.json")]), 0)

    def count(self, table):
        with self.owner() as conn:
            return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]

    def test_the_walkthrough_records_live_in_postgres_and_survive_a_restart(self):
        for table in TABLES:
            self.assertGreater(self.count(table), 0, table)
        fixture = str(self.tmp / "fixture.sqlite3")
        settings = Settings(db_path=fixture, database_url=self.app_url, migration_database_url=self.owner_url,
                            worker_poll_seconds=0)
        with TestClient(create_app(settings=settings)) as client:
            listed = client.get("/v1/connections", headers=OPERATOR).json()["connections"]
            self.assertEqual(len(listed), self.count("connection_records"))
            connection = listed[0]
            self.assertEqual(connection["state"], "connected")
            service = client.app.state.connections
            events = service.events(DEMO_PRINCIPALS["demo-operator-key"], connection["id"])
            self.assertEqual(events[0]["type"], "connection.created")
            self.assertTrue(events[0]["at"].endswith("+00:00"))
            with self.assertRaises(HTTPException) as caught:
                service.get(DEMO_PRINCIPALS["demo-other-agent-key"], connection["id"])
            self.assertEqual(caught.exception.status_code, 404)
        with sqlite3.connect(fixture) as conn:
            for table in TABLES:
                self.assertEqual(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0, table)

    def test_another_tenant_sees_no_rows_and_evidence_is_append_only(self):
        with psycopg.connect(self.app_url) as conn:
            conn.execute("SELECT set_config('app.tenant_id', 'other_demo', false)")
            for table in TABLES:
                self.assertEqual(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0, table)
        for statement in ("UPDATE connection_events SET type = 'x'", "DELETE FROM connection_check_runs",
                          "UPDATE lab_runs SET request_hash = 'x'", "DELETE FROM connection_records"):
            with psycopg.connect(self.app_url) as conn, self.subTest(statement):
                conn.execute("SELECT set_config('app.tenant_id', 'maison_demo', false)")
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    conn.execute(statement)

    def test_nul_characters_are_rejected_before_storage(self):
        before = self.count("connection_records")
        settings = Settings(db_path=str(self.tmp / "fixture.sqlite3"), database_url=self.app_url,
                            migration_database_url=self.owner_url, worker_poll_seconds=0)
        with TestClient(create_app(settings=settings)) as client:
            existing = client.get("/v1/connections", headers=OPERATOR).json()["connections"][0]
            bad = client.post("/v1/connections", headers=OPERATOR, json={
                "website_id": existing["website"]["id"], "environment": "fixture",
                "provider": "Lab\x00OMS", "base_url": "http://127.0.0.1:1",
                "test_resources": {"customer_id": "cus_alice", "order_id": "ord_1001",
                                   "denied_customer_id": "cus_bob"}})
            self.assertEqual(bad.status_code, 422, bad.text)
            bad = client.post("/v1/lab/runs", headers={**OPERATOR, "Idempotency-Key": "nul"}, json={
                "connection_id": existing["id"], "mode": "read", "input": {"note": "a\x00b"}})
            self.assertEqual(bad.status_code, 422, bad.text)
        self.assertEqual(self.count("connection_records"), before)

    def test_rollback_is_refused_while_connections_exist(self):
        with self.assertRaisesRegex(psycopg.errors.RaiseException, "connection records exist"):
            migrate(self.owner_url, target=11)
        self.assertGreater(self.count("connection_records"), 0)
