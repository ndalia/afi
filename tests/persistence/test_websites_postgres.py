"""Website records on the PostgreSQL ledger (migration 0008): tenant isolation under RLS, the owner-confirmed
per-tenant limits (2 concurrent, 30 per hour) held across separate gateway processes, the stale out-of-order
inspection guard, lease expiry of a stopped process's jobs, and upgrading a 0007 database."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from fastapi import HTTPException
from fastapi.testclient import TestClient

from gateway.app import create_app

from gateway.auth import DEMO_PRINCIPALS, Principal
from gateway.config import Settings
from gateway.websites import inspection
from gateway.websites.egress import EgressPolicy
from gateway.websites.fixture_site import FixtureWebsite
from gateway.websites.service import WebsiteService
from tests.persistence.support import PostgresTestCase, psycopg, requires_postgres

if psycopg is not None:
    from gateway.persistence.ledger import create_pool
    from gateway.persistence.migrate import migrate
    from gateway.websites.postgres import PostgresWebsiteRepository

SHORT_LEASE = timedelta(seconds=1)
ROOT = Path(__file__).resolve().parents[2]
OPERATOR = DEMO_PRINCIPALS["demo-operator-key"]
VIEWER = DEMO_PRINCIPALS["demo-viewer-key"]
OTHER = Principal("other_demo", "operator_other", "operator", None, frozenset(), OPERATOR.permissions)

# One gateway process: its own pool and executor, registering ``paths`` concurrently at ``START``.
PROCESS = """
import json, os, sys, threading, time
from fastapi import HTTPException
from gateway.auth import DEMO_PRINCIPALS
from gateway.persistence.ledger import create_pool
from gateway.websites import inspection
from gateway.websites.egress import EgressPolicy
from gateway.websites.postgres import PostgresWebsiteRepository
from gateway.websites.service import WebsiteService

def slow(target, **kwargs):
    time.sleep(3)
    return inspection.pinned_fetch(target, **kwargs)

origin, paths = os.environ["ORIGIN"], os.environ["PATHS"].split(",")
pool = create_pool(os.environ["APP_URL"], max_size=len(paths) + 2)
service = WebsiteService(PostgresWebsiteRepository(pool), policy=EgressPolicy.named("slice_a_fixture", (origin,)),
                         implemented_kinds={"http"}, page_fetcher=slow)
codes = []
def register(path):
    try:
        codes.append(service.register(DEMO_PRINCIPALS["demo-operator-key"], origin + path, None)[0])
    except HTTPException as exc:
        codes.append((exc.status_code, exc.detail["code"]))
time.sleep(max(0, float(os.environ["START"]) - time.time()))
threads = [threading.Thread(target=register, args=(p,)) for p in paths]
[t.start() for t in threads]
[t.join() for t in threads]
print(json.dumps(codes))
service.wait_idle()
service.close()
pool.close()
"""


@requires_postgres
class PostgresWebsiteTest(PostgresTestCase):
    def setUp(self):
        super().setUp()
        try:
            self.site = FixtureWebsite().start()
        except PermissionError:
            self.skipTest("Local fixture socket is unavailable in this sandbox")
        self.addCleanup(self.site.stop)
        migrate(self.owner_url)
        self.grant_app_role()
        self.provision("maison_demo", "other_demo")

    def provision(self, *tenants):
        with self.owner() as conn:
            for tenant in tenants:
                conn.execute("INSERT INTO tenants (id, name, policy_version) VALUES (%s, %s, 1)", (tenant, tenant))

    def url(self, path):
        return self.site.origin + path

    def service(self, **kwargs):
        """A separate gateway instance: its own connection pool and job executor over the same database."""
        pool = create_pool(self.app_url, max_size=4)
        self.addCleanup(pool.close)
        service = WebsiteService(PostgresWebsiteRepository(pool),
                                 policy=EgressPolicy.named("slice_a_fixture", (self.site.origin,)),
                                 implemented_kinds={"demo", "http"}, **kwargs)
        self.addCleanup(service.close)
        return service

    def blocking(self):
        release, started = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def fetch(target, **kwargs):
            started.set()
            release.wait(10)
            return inspection.pinned_fetch(target, **kwargs)
        return release, started, fetch

    def rows(self, table, tenant):
        with psycopg.connect(self.app_url) as conn:
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
            return conn.execute(f"SELECT id, tenant_id FROM {table}").fetchall()

    def test_records_are_tenant_isolated_by_rls(self):
        service = self.service()
        _, mine = service.register(OPERATOR, self.url("/marketing"), None)
        service.wait_idle()
        _, theirs = self.service().register(OTHER, self.url("/marketing"), None)
        self.assertNotEqual(mine["id"], theirs["id"])
        self.assertEqual(service.get(VIEWER, mine["id"])["status"], "reachable")
        for call in (lambda: service.get(OTHER, mine["id"]), lambda: service.reinspect(OTHER, mine["id"], None)):
            with self.assertRaises(HTTPException) as caught:
                call()
            self.assertEqual((caught.exception.status_code, caught.exception.detail["code"]), (404, "website_not_found"))
        self.assertIsNone(service.lookup("other_demo", mine["id"]))
        for table in ("websites", "website_inspections"):
            self.assertEqual({r[1] for r in self.rows(table, "maison_demo")}, {"maison_demo"})
            self.assertEqual(len(self.rows(table, "nobody")), 0)
        with psycopg.connect(self.app_url) as conn:
            conn.execute("SELECT set_config('app.tenant_id', 'maison_demo', true)")
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                conn.execute("INSERT INTO websites (tenant_id, id, submitted_url, normalized_url, origin, status,"
                             " created_at, created_by) VALUES ('other_demo', 'web_x', 'u', 'u', 'o', 'queued', now(), 'p')")

    def test_concurrent_limit_holds_across_gateway_processes(self):
        env = {**os.environ, "APP_URL": self.app_url, "ORIGIN": self.site.origin, "START": str(time.time() + 8),
               "PYTHONPATH": str(ROOT)}
        procs = [subprocess.Popen([sys.executable, "-c", PROCESS], cwd=ROOT, stdout=subprocess.PIPE, text=True,
                                  env={**env, "PATHS": paths})
                 for paths in ("/marketing,/storefront,/status.json", "/openapi.json,/large,/misleading")]
        codes = []
        for proc in procs:
            out, _ = proc.communicate(timeout=60)
            self.assertEqual(proc.returncode, 0)
            codes += [c if isinstance(c, int) else tuple(c) for c in json.loads(out.strip().splitlines()[-1])]
        self.assertEqual((codes.count(202), codes.count((429, "inspection_limit_reached")), len(codes)), (2, 4, 6))
        with self.owner() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM website_inspections").fetchone()[0], 2)
        self.assertEqual(self.service().register(OTHER, self.url("/marketing"), None)[0], 202)

    def test_a_limit_check_waits_for_another_process_admitting_the_last_slots(self):
        """Another process holds the tenant's limit lock while admitting two jobs; this one must count them."""
        service = self.service()
        with psycopg.connect(self.app_url) as other:
            other.execute("SELECT set_config('app.tenant_id', 'maison_demo', true)")
            other.execute("SELECT pg_advisory_xact_lock(hashtextextended('afi.websites:' || 'maison_demo', 0))")
            other.execute("INSERT INTO websites (tenant_id, id, submitted_url, normalized_url, origin, status,"
                          " created_at, created_by) VALUES ('maison_demo', 'web_other', 'u', 'u', 'o', 'queued', now(), 'p')")
            other.execute("INSERT INTO website_inspections (tenant_id, id, website_id, state, egress_profile,"
                          " requested_at, requested_by, lease_expires_at) SELECT 'maison_demo', 'insp_' || n,"
                          " 'web_other', 'queued', 'slice_a_fixture', now(), 'p', now() + interval '2 minutes'"
                          " FROM generate_series(1, 2) n")
            outcome = []
            def register():
                try:
                    outcome.append(service.register(OPERATOR, self.url("/marketing"), None)[0])
                except HTTPException as exc:
                    outcome.append(exc.status_code)
            thread = threading.Thread(target=register)
            thread.start()
            thread.join(1)
            self.assertTrue(thread.is_alive(), "the limit check did not wait for the other process")
        thread.join(10)
        self.assertEqual(outcome, [429])

    def test_hourly_limit_counts_every_process(self):
        first, second = self.service(), self.service()
        _, view = first.register(OPERATOR, self.url("/marketing"), None)
        first.wait_idle()
        for n in range(29):
            service = (first, second)[n % 2]
            service.reinspect(OPERATOR, view["id"], None)
            service.wait_idle()
        for service in (first, second):
            with self.assertRaises(HTTPException) as caught:
                service.reinspect(OPERATOR, view["id"], None)
            self.assertEqual(caught.exception.status_code, 429)
            self.assertGreater(int(caught.exception.headers["Retry-After"]), 3000)
        self.assertEqual(second.register(OTHER, self.url("/marketing"), None)[0], 202)

    def test_an_older_inspection_finishing_late_in_another_process_does_not_replace_the_latest(self):
        release, started, fetch = self.blocking()
        slow, fast = self.service(page_fetcher=fetch), self.service()
        _, view = slow.register(OPERATOR, self.url("/marketing"), None)
        self.assertTrue(started.wait(5))
        fast.reinspect(OPERATOR, view["id"], self.url("/openapi.json"))
        fast.wait_idle()
        self.assertEqual(fast.get(OPERATOR, view["id"])["status"], "integration_candidate")
        release.set()
        slow.wait_idle()
        website = fast.get(OPERATOR, view["id"])
        self.assertEqual([i["state"] for i in website["inspections"]], ["completed", "completed"])
        self.assertEqual([i["result"] for i in website["inspections"]], ["integration_candidate", "reachable"])
        self.assertEqual((website["status"], website["latest_inspection"]["result"]),
                         ("integration_candidate", "integration_candidate"))
        with self.owner() as conn, self.assertRaisesRegex(psycopg.errors.RaiseException, "immutable"):
            conn.execute("UPDATE website_inspections SET result = 'tampered'")

    def stopped(self, **kwargs):
        """A process that stopped renewing its jobs: a short lease and no renewal."""
        return self.service(lease=SHORT_LEASE, renew_every=None, **kwargs)

    def test_a_stopped_process_jobs_expire_and_free_their_slots(self):
        release, started, fetch = self.blocking()
        stopped = self.stopped(page_fetcher=fetch)
        _, view = stopped.register(OPERATOR, self.url("/marketing"), None)
        stopped.register(OPERATOR, self.url("/storefront"), None)
        self.assertTrue(started.wait(5))
        time.sleep(SHORT_LEASE.total_seconds() + 0.5)
        later = self.service()
        latest = later.get(OPERATOR, view["id"])["latest_inspection"]
        self.assertEqual((latest["state"], latest["error"]["code"]), ("interrupted", "inspection_interrupted"))
        self.assertEqual(later.register(OPERATOR, self.url("/status.json"), None)[0], 202)
        release.set()
        stopped.wait_idle()
        self.assertEqual(later.get(OPERATOR, view["id"])["latest_inspection"]["state"], "interrupted")
        self.assertEqual(later.get(OPERATOR, view["id"])["status"], "unreachable")

    def test_polling_an_expired_job_does_not_deadlock_with_a_reinspection(self):
        release, started, fetch = self.blocking()
        stopped = self.stopped(page_fetcher=fetch)
        _, view = stopped.register(OPERATOR, self.url("/marketing"), None)
        self.assertTrue(started.wait(5))
        time.sleep(SHORT_LEASE.total_seconds() + 0.5)
        later_now = datetime.now(timezone.utc)
        later = self.service()
        polled, errors = [], []
        def poll():
            try:
                polled.append(later.get(OPERATOR, view["id"])["latest_inspection"]["state"])
            except Exception as exc:  # a deadlock surfaces here as psycopg.errors.DeadlockDetected
                errors.append(exc)
        repo = PostgresWebsiteRepository(later.repo.pool)
        with repo.tx("maison_demo") as tx:  # a re-inspection's order: limit lock, website row, then expiry
            tx.lock_limits()
            tx.website(view["id"], for_update=True)
            poller = threading.Thread(target=poll)
            poller.start()
            time.sleep(1.5)  # past deadlock_timeout (1s), so a lock-order cycle would be detected
            tx.expire(later_now, {"error": {"code": "inspection_interrupted", "message": "test"}})
        poller.join(10)
        self.assertEqual((errors, polled), ([], ["interrupted"]))
        release.set()
        stopped.wait_idle()

    def test_interrupting_an_older_job_keeps_the_status_of_a_newer_running_request(self):
        old_release, old_started, old_fetch = self.blocking()
        new_release, new_started, new_fetch = self.blocking()
        stopped = self.stopped(page_fetcher=old_fetch)
        _, view = stopped.register(OPERATOR, self.url("/marketing"), None)
        self.assertTrue(old_started.wait(5))
        self.service(page_fetcher=new_fetch).reinspect(OPERATOR, view["id"], None)  # before the old lease lapses
        self.assertTrue(new_started.wait(5))
        time.sleep(SHORT_LEASE.total_seconds() + 0.5)
        website = self.service().get(OPERATOR, view["id"])
        self.assertEqual([i["state"] for i in website["inspections"]], ["running", "interrupted"])
        self.assertEqual(website["status"], "inspecting")
        new_release.set()
        old_release.set()

    def test_a_job_waiting_in_a_busy_queue_is_not_reported_interrupted(self):
        release, started, fetch = self.blocking()
        busy = self.service(page_fetcher=fetch, workers=1, lease=SHORT_LEASE, renew_every=SHORT_LEASE / 4)
        _, running = busy.register(OPERATOR, self.url("/marketing"), None)
        self.assertTrue(started.wait(5))
        _, waiting = busy.register(OPERATOR, self.url("/storefront"), None)
        time.sleep(SHORT_LEASE.total_seconds() * 2)
        other = self.service()
        self.assertEqual(other.get(OPERATOR, running["id"])["latest_inspection"]["state"], "running")
        self.assertEqual(other.get(OPERATOR, waiting["id"])["latest_inspection"]["state"], "queued")
        release.set()
        busy.wait_idle()
        for view in (running, waiting):
            self.assertEqual(other.get(OPERATOR, view["id"])["latest_inspection"]["state"], "completed")

    def test_leases_use_the_database_clock(self):
        release, started, fetch = self.blocking()
        live = self.service(page_fetcher=fetch)
        _, view = live.register(OPERATOR, self.url("/marketing"), None)
        self.assertTrue(started.wait(5))
        fast = self.service(clock=lambda: datetime.now(timezone.utc) + timedelta(minutes=3))
        self.assertEqual(fast.get(OPERATOR, view["id"])["latest_inspection"]["state"], "running")
        slow = self.service(page_fetcher=fetch, clock=lambda: datetime.now(timezone.utc) - timedelta(minutes=3))
        slow.reinspect(OPERATOR, view["id"], None)
        with self.owner() as conn:
            remaining = [r[0] for r in conn.execute("SELECT lease_expires_at - now() FROM website_inspections"
                                                    " WHERE state IN ('queued', 'running')").fetchall()]
        self.assertEqual(len(remaining), 2)
        for left in remaining:
            self.assertTrue(timedelta(seconds=90) < left <= timedelta(minutes=2), left)
        release.set()
        live.wait_idle()
        slow.wait_idle()


@requires_postgres
class PostgresGatewayWebsiteTest(PostgresTestCase):
    def test_gateway_on_postgres_keeps_website_records_in_the_ledger(self):
        migrate(self.owner_url)
        self.grant_app_role()
        with tempfile.TemporaryDirectory() as tmp, FixtureWebsite() as site:
            settings = Settings(db_path=os.path.join(tmp, "fixture.sqlite3"), database_url=self.app_url,
                                migration_database_url=self.owner_url, worker_poll_seconds=0,
                                website_egress="slice_a_fixture", website_fixture_origins=(site.origin,))
            app = create_app(settings=settings)
            with TestClient(app) as client:
                created = client.post("/v1/websites", headers={"Authorization": "Bearer demo-viewer-key"},
                                      json={"url": site.origin + "/marketing"})
                self.assertEqual(created.status_code, 202, created.text)
                app.state.websites.wait_idle()
                self.assertEqual(client.get(f"/v1/websites/{created.json()['id']}",
                                            headers={"Authorization": "Bearer demo-operator-key"}).json()["status"],
                                 "reachable")
                with app.state.store.tx() as conn:
                    self.assertIsNone(conn.execute("SELECT name FROM sqlite_master WHERE name='websites'").fetchone())
        with self.owner() as conn:
            self.assertEqual(conn.execute("SELECT tenant_id, status FROM websites").fetchall(),
                             [("maison_demo", "reachable")])


@requires_postgres
class WebsiteMigrationTest(PostgresTestCase):
    def test_upgrade_from_0007_keeps_the_ledger_and_rollback_refuses_to_drop_websites(self):
        migrate(self.owner_url, target=7)
        with self.owner() as conn:
            conn.execute("INSERT INTO tenants VALUES ('maison_demo', 'Maison', 1)")
            conn.execute("INSERT INTO provisioning_events (tenant_id, type, actor) VALUES ('maison_demo', 'grant', 'ops')")
            self.assertIsNone(conn.execute("SELECT to_regclass('websites')").fetchone()[0])
        self.assertEqual(migrate(self.owner_url, target=8), 8)
        self.grant_app_role()
        with FixtureWebsite() as site:
            pool = create_pool(self.app_url, max_size=2)
            self.addCleanup(pool.close)
            service = WebsiteService(PostgresWebsiteRepository(pool),
                                     policy=EgressPolicy.named("slice_a_fixture", (site.origin,)),
                                     implemented_kinds={"http"})
            self.addCleanup(service.close)
            _, view = service.register(OPERATOR, site.origin + "/marketing", None)
            service.wait_idle()
            self.assertEqual(service.get(OPERATOR, view["id"])["status"], "reachable")
        with self.owner() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM provisioning_events").fetchone()[0], 1)
        with self.assertRaisesRegex(psycopg.errors.RaiseException, "website records exist"):
            migrate(self.owner_url, target=7)
        with self.owner() as conn:
            self.assertIsNotNone(conn.execute("SELECT to_regclass('websites')").fetchone()[0])
