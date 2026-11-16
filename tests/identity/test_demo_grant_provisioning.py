"""D-2: on PostgreSQL a sandbox demo company gets its demo customer grants only from the explicit
provisioning command, which is idempotent, refuses live companies and audits every run.

The provider is the fake OMS in its own process; effects are counted from its admin API, not from
gateway state."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.company import load_profiles
from gateway.config import Settings
from persistence.support import APP_PASSWORD, PostgresTestCase, requires_postgres

try:
    from gateway.persistence.grant_provisioning import ProvisioningRefused, provision_demo_grants
    from gateway.persistence.migrate import migrate
except ImportError:  # optional `postgres` extra not installed; requires_postgres skips the tests
    migrate = None

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "provision_demo_grants.py"
ADMIN = "fake-admin-token"
CREDENTIAL = "tok-maison-sandbox-not-a-real-secret"
AGENT = {"Authorization": "Bearer demo-agent-key"}
OPERATOR = {"Authorization": "Bearer demo-operator-key"}


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def sandbox_profile(base_url: str) -> dict:
    return {"tenant_id": "maison_demo", "display_name": "Maison Sandbox", "environment": "sandbox",
            "currency": "USD", "capabilities": ["products.search", "orders.track", "returns.create"],
            "connectors": [{"id": "oms", "kind": "http", "provider": "Fake OMS",
                            "roles": ["read", "write", "verify"],
                            "settings": {"base_url": base_url, "timeout_ms": 2000, "idempotent_writes": True,
                                         "lookup_by_operation": True},
                            "credential_ref": "MAISON_DEMO_OMS_TOKEN"}],
            "bindings": {"read": "oms", "write": "oms", "verify": "oms"}}


class ScriptWithoutDatabaseTests(TestCase):
    def test_the_command_needs_the_owner_url_and_says_so(self):
        env = {k: v for k, v in os.environ.items() if k != "GATEWAY_MIGRATION_DATABASE_URL"}
        done = subprocess.run([sys.executable, str(SCRIPT), "--tenant", "maison_demo"], env=env,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 2)
        self.assertIn("GATEWAY_MIGRATION_DATABASE_URL", done.stderr)
        self.assertEqual(done.stdout, "")


@requires_postgres
class DemoGrantProvisioningTests(PostgresTestCase):
    def setUp(self):
        super().setUp()
        migrate(self.owner_url)
        self.grant_app_role()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.base_url = f"http://127.0.0.1:{free_port()}"
        self.start_provider()
        self.config = self.tmp / "maison-sandbox.json"
        self.config.write_text(json.dumps(sandbox_profile(self.base_url)))
        self.profile = load_profiles(str(self.config))["maison_demo"]
        env = patch.dict(os.environ, {"MAISON_DEMO_OMS_TOKEN": CREDENTIAL})
        env.start()
        self.addCleanup(env.stop)
        settings = Settings(db_path=str(self.tmp / "gateway.sqlite3"), database_url=self.app_url,
                            migration_database_url=self.owner_url, worker_poll_seconds=0,
                            company_config=str(self.config))
        self.app = create_app(settings=replace(settings))
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.worker = self.app.state.worker

    def start_provider(self):
        port = self.base_url.rsplit(":", 1)[1]
        process = subprocess.Popen(
            [sys.executable, "-m", "gateway.commerce.fake_provider", "--port", port,
             "--db", str(self.tmp / "provider.db"), "--tenant-token", f"maison_demo={CREDENTIAL}",
             "--admin-token", ADMIN], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (process.terminate(), process.wait(10)))
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                httpx.get(self.base_url + "/docs", timeout=0.5).close()
                return
            except httpx.HTTPError:
                time.sleep(0.05)
        raise RuntimeError("fake provider did not start")

    def provider_returns(self) -> int:
        response = httpx.get(self.base_url + "/_admin/returns", headers={"Authorization": f"Bearer {ADMIN}"})
        return len(response.raise_for_status().json())

    def run_script(self, *args):
        env = {**os.environ, "GATEWAY_MIGRATION_DATABASE_URL": self.owner_url,
               "GATEWAY_COMPANY_CONFIG": str(self.config)}
        return subprocess.run([sys.executable, str(SCRIPT), *args], env=env, capture_output=True, text=True,
                              timeout=60)

    def approved_return(self):
        intent = self.client.post("/v1/intents", headers={**AGENT, "Idempotency-Key": str(uuid4())},
                                  json={"capability": "returns.create",
                                        "input": {"order_id": "ord_1001", "reason": "Wrong item"},
                                        "constraints": {"max_fee_cents": 0}}).json()
        self.assertEqual(intent["status"], "pending_approval", intent)
        response = self.client.post(f"/v1/intents/{intent['id']}/approval", headers=OPERATOR,
                                    json={"decision": "approve", "plan_hash": intent["approval"]["plan_hash"]})
        self.assertEqual(response.status_code, 200, response.text)
        self.worker.dispatch_once()
        self.worker.verify_once()
        return self.client.get(f"/v1/intents/{intent['id']}", headers=AGENT).json()

    def rows(self, query, *params):
        with self.owner() as conn:
            return conn.execute(query, params).fetchall()

    def test_startup_seeds_no_grant_for_a_sandbox_company(self):
        self.assertEqual(self.rows("SELECT id FROM grants WHERE tenant_id = 'maison_demo'"), [])
        self.assertEqual(self.rows("SELECT id FROM provisioning_events"), [])

    def test_an_approved_sandbox_write_is_refused_before_provisioning_and_succeeds_after(self):
        refused = self.approved_return()
        self.assertEqual((refused["status"], refused["error"]["code"]), ("denied", "delegation_revoked"), refused)
        self.assertEqual(self.provider_returns(), 0)

        done = self.run_script("--tenant", "maison_demo", "--actor", "bot-08")
        self.assertEqual(done.returncode, 0, done.stderr)
        summary = json.loads(done.stdout)
        self.assertEqual((summary["created"], summary["already_present"], summary["label"]),
                         (["grant_demo_alice"], [], "demo"))
        for secret in (self.owner_url, APP_PASSWORD, CREDENTIAL):
            self.assertNotIn(secret, done.stdout + done.stderr)

        succeeded = self.approved_return()
        self.assertEqual((succeeded["status"], succeeded["receipt"]["verification"]), ("succeeded", "verified"),
                         succeeded)
        self.assertEqual(self.provider_returns(), 1)

    def test_a_rerun_creates_nothing_and_every_run_is_audited(self):
        first = provision_demo_grants(self.owner_url, self.profile, actor="operator-a")
        second = provision_demo_grants(self.owner_url, self.profile, actor="operator-b")
        self.assertEqual((first.created, first.already_present), (("grant_demo_alice",), ()))
        self.assertEqual((second.created, second.already_present), ((), ("grant_demo_alice",)))
        self.assertEqual(self.rows("SELECT id, client_id, customer_id FROM grants WHERE tenant_id = 'maison_demo'"),
                         [("grant_demo_alice", "agent_alice", "cus_alice")])
        events = self.rows("SELECT id, tenant_id, type, actor, data, created_at FROM provisioning_events ORDER BY id")
        self.assertEqual([(e[1], e[2], e[3], e[4]["created"]) for e in events],
                         [("maison_demo", "demo_grants.provisioned", "operator-a", ["grant_demo_alice"]),
                          ("maison_demo", "demo_grants.provisioned", "operator-b", [])])
        self.assertEqual([e[0] for e in events], [first.audit_event_id, second.audit_event_id])
        self.assertIsNotNone(events[0][5])
        self.assertNotIn(CREDENTIAL, json.dumps([e[4] for e in events]))

    def test_the_script_rerun_reports_the_existing_grant(self):
        self.assertEqual(self.run_script("--tenant", "maison_demo").returncode, 0)
        again = self.run_script("--tenant", "maison_demo")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual((json.loads(again.stdout)["created"], json.loads(again.stdout)["already_present"]),
                         ([], ["grant_demo_alice"]))
        self.assertEqual(len(self.rows("SELECT id FROM grants")), 1)

    def test_a_live_company_is_refused_and_nothing_is_written(self):
        live = self.profile.model_copy(update={"environment": "live"})
        with self.assertRaisesRegex(ProvisioningRefused, "live company"):
            provision_demo_grants(self.owner_url, live, actor="operator-a")
        live_config = self.tmp / "live" / "maison-live.json"
        live_config.parent.mkdir()
        live_config.write_text(json.dumps({**sandbox_profile(self.base_url), "environment": "live"}))
        done = self.run_script("--tenant", "maison_demo", "--company-config", str(live_config))
        self.assertEqual(done.returncode, 3)
        self.assertIn("refused", done.stderr)
        self.assertEqual(self.rows("SELECT id FROM grants"), [])
        self.assertEqual(self.rows("SELECT id FROM provisioning_events"), [])

    def test_a_tenant_without_demo_customers_or_ledger_row_is_refused(self):
        stranger = self.profile.model_copy(update={"tenant_id": "acme_sandbox"})
        with self.assertRaisesRegex(ProvisioningRefused, "no demo customers"):
            provision_demo_grants(self.owner_url, stranger, actor="operator-a")
        unprovisioned = load_profiles(None)["other_demo"]
        with self.assertRaisesRegex(ProvisioningRefused, "not in the ledger"):
            provision_demo_grants(self.owner_url, unprovisioned, actor="operator-a")
        self.assertEqual(self.run_script("--tenant", "nobody").returncode, 2)
        self.assertEqual(self.rows("SELECT id FROM provisioning_events"), [])

    def test_a_revoked_or_shadowed_demo_grant_refuses_the_run_instead_of_reporting_it_present(self):
        with self.owner() as conn:
            conn.execute("INSERT INTO grants (tenant_id, id, client_id, customer_id, scopes, consented_at, expires_at) "
                         "VALUES ('maison_demo', 'grant_real_alice', 'agent_alice', 'cus_alice', '{orders:read}', "
                         "now(), now() + interval '1 day')")
        with self.assertRaisesRegex(ProvisioningRefused, "grant_demo_alice"):
            provision_demo_grants(self.owner_url, self.profile, actor="operator-a")
        self.assertEqual(self.rows("SELECT id FROM grants"), [("grant_real_alice",)])
        with self.owner() as conn:
            conn.execute("UPDATE grants SET revoked_at = now() WHERE id = 'grant_real_alice'")
        provision_demo_grants(self.owner_url, self.profile, actor="operator-a")
        with self.owner() as conn:
            conn.execute("UPDATE grants SET revoked_at = now() WHERE id = 'grant_demo_alice'")
        done = self.run_script("--tenant", "maison_demo")
        self.assertEqual((done.returncode, done.stdout), (3, ""))
        self.assertIn("revoked", done.stderr)
        self.assertEqual(len(self.rows("SELECT id FROM provisioning_events")), 1)

    def test_rolling_back_the_migration_refuses_to_drop_audit_history(self):
        import psycopg
        migrate(self.owner_url, target=6)
        migrate(self.owner_url)
        provision_demo_grants(self.owner_url, self.profile, actor="operator-a")
        with self.assertRaisesRegex(psycopg.Error, "audit history"):
            migrate(self.owner_url, target=6)
        self.assertEqual([r[0] for r in self.rows("SELECT actor FROM provisioning_events")], ["operator-a"])

    def test_the_audit_trail_is_append_only_and_read_only_for_the_app_role(self):
        provision_demo_grants(self.owner_url, self.profile, actor="operator-a")
        import psycopg
        with self.assertRaises(psycopg.Error):
            with self.owner() as conn:
                conn.execute("UPDATE provisioning_events SET actor = 'someone-else'")
        with self.assertRaises(psycopg.Error):
            with self.owner() as conn:
                conn.execute("DELETE FROM provisioning_events")
        with psycopg.connect(self.app_url, autocommit=True) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM provisioning_events").fetchone()[0], 0)
            conn.execute("SELECT set_config('app.tenant_id', 'maison_demo', false)")
            self.assertEqual(conn.execute("SELECT actor FROM provisioning_events").fetchall(), [("operator-a",)])
            with self.assertRaises(psycopg.Error):
                conn.execute("INSERT INTO provisioning_events (tenant_id, type, actor) "
                             "VALUES ('maison_demo', 'demo_grants.provisioned', 'forged')")
