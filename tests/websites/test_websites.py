"""Website records, persisted inspection jobs and registry matching against the Slice A fixture website."""
from dataclasses import replace
from datetime import datetime, timezone
import os
import socket
import tempfile
import threading
import time
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.auth import DEMO_PRINCIPALS, Principal
from gateway.config import Settings
from gateway.db import Store
from gateway.websites import inspection
from gateway.websites.egress import EgressConfigError, EgressPolicy
from gateway.websites.fixture_site import FixtureWebsite
from gateway.websites.service import WebsiteService

OPERATOR = {"Authorization": "Bearer demo-operator-key"}
VIEWER = {"Authorization": "Bearer demo-viewer-key"}
AGENT = {"Authorization": "Bearer demo-agent-key"}
OTHER_TENANT = Principal("other_demo", "operator_other", "operator", None, frozenset(),
                         DEMO_PRINCIPALS["demo-operator-key"].permissions)


class FixtureCase(TestCase):
    def setUp(self):
        try:
            self.site = FixtureWebsite().start()
        except PermissionError:
            self.skipTest("Local fixture socket is unavailable in this sandbox")
        self.addCleanup(self.site.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "gateway.db")

    def url(self, path):
        return self.site.origin + path


class WebsiteApiTests(FixtureCase):
    def setUp(self):
        super().setUp()
        settings = replace(Settings(), db_path=self.db, website_egress="slice_a_fixture",
                           website_fixture_origins=(self.site.origin,))
        self.app = create_app(settings=settings)
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def register(self, path, descriptor=None, headers=OPERATOR):
        body = {"url": self.url(path)}
        if descriptor:
            body["descriptor"] = {"kind": "openapi", "url": self.url(descriptor)}
        return self.client.post("/v1/websites", json=body, headers=headers)

    def inspected(self, response):
        self.assertEqual(response.status_code, 202, response.text)
        self.app.state.websites.wait_idle()
        result = self.client.get(f"/v1/websites/{response.json()['id']}", headers=VIEWER)
        self.assertEqual(result.status_code, 200)
        return result.json()

    def test_storefront_with_descriptor_matches_only_the_implemented_http_adapter(self):
        website = self.inspected(self.register("/storefront", "/openapi.json"))
        latest = website["latest_inspection"]
        self.assertEqual((website["status"], latest["state"], latest["result"]),
                         ("integration_candidate", "completed", "integration_candidate"))
        self.assertEqual(latest["egress_profile"], "slice_a_fixture")
        self.assertEqual((latest["public_inspection_only"], latest["private_access"], latest["write_ready"]),
                         (True, False, False))
        candidates = {c["adapter_id"]: c for c in latest["integration_candidates"]}
        http = candidates["http"]
        self.assertEqual((http["implementation"], http["confidence"], http["next_action"], http["selected"]),
                         ("implemented", "descriptor_match", "connect_account", False))
        self.assertEqual(set(http["supported_capabilities"]), {"products.search", "orders.track"})
        self.assertIn("returns.create", {u["capability"] for u in http["unavailable_capabilities"]})
        self.assertEqual(http["required_connection"]["account_verification"], "required")
        self.assertEqual((candidates["shopify"]["implementation"], candidates["shopify"]["confidence"]),
                         ("planned", "hint_only"))
        self.assertEqual(candidates["mcp_server"]["next_action"], "integration_not_supported")
        analysis = latest["descriptor_analysis"]
        self.assertEqual((analysis["status"], analysis["proposal_only"], analysis["write"]["status"]),
                         ("analyzed", True, "not_enabled"))
        self.assertEqual(analysis["declared_base_url"], "http://127.0.0.1:8092")
        self.assertEqual({d["kind"] for d in latest["declared_descriptors"]}, {"openapi", "mcp"})
        self.assertTrue(all(d["status"] == "declared_unverified" for d in latest["declared_descriptors"]))
        self.assertEqual(self.site.hits, ["/storefront", "/openapi.json"])
        self.assertIn("website_ownership", {t["check"] for t in latest["tests_not_performed"]})
        self.assertEqual(latest["next_actions"][0], {"action": "connect_account", "adapter_id": "http", "url": None,
            "message": "Connect a test account for this adapter; nothing is connected or published yet"})
        self.assertEqual(website["schema_version"], "website-inspection/v1")

    def test_hints_alone_are_never_an_integration_candidate(self):
        latest = self.inspected(self.register("/storefront"))["latest_inspection"]
        self.assertEqual(latest["result"], "reachable")
        self.assertEqual([c["implementation"] for c in latest["integration_candidates"]], ["planned", "planned"])
        supply = next(a for a in latest["next_actions"] if a["action"] == "supply_descriptor")
        self.assertEqual(supply["url"], self.url("/openapi.json"))
        self.assertEqual(self.site.hits, ["/storefront"])

    def test_differently_shaped_api_needs_an_adapter(self):
        latest = self.inspected(self.register("/marketing", "/acme-openapi.json"))["latest_inspection"]
        self.assertEqual(latest["result"], "reachable")
        http = latest["integration_candidates"][0]
        self.assertEqual((http["confidence"], http["next_action"], http["supported_capabilities"]),
                         ("partial_descriptor_match", "configure_custom_api", []))

    def test_unsafe_or_invalid_descriptors_fail_safely(self):
        cases = {"/malformed-openapi.json": ("rejected", "descriptor_rejected"),
                 "/swagger2.json": ("rejected", "descriptor_rejected"),
                 "/huge-openapi.json": ("fetch_failed", "descriptor_too_large"),
                 "/descriptor-redirect-private": ("fetch_failed", "destination_blocked"),
                 "/missing.json": ("fetch_failed", "descriptor_http_error")}
        for index, (descriptor, (status, code)) in enumerate(cases.items()):
            with self.subTest(descriptor=descriptor):
                latest = self.inspected(self.register(f"/marketing-{index}", descriptor))["latest_inspection"]
                analysis = latest["descriptor_analysis"]
                self.assertEqual((analysis["status"], analysis["error"]["code"]), (status, code))
                self.assertEqual(latest["integration_candidates"], [])
                self.assertIn("review_descriptor", {a["action"] for a in latest["next_actions"]})

    def test_page_outcomes(self):
        for path, result, code in (("/loop-a", "unreachable", "redirect_loop"),
                                   ("/redirect-private", "blocked_destination", "destination_blocked"),
                                   ("/redirect-loopback", "blocked_destination", "invalid_url"),
                                   ("/status.json", "unsupported_site", None),
                                   ("/misleading", "reachable", None)):
            with self.subTest(path=path):
                latest = self.inspected(self.register(path))["latest_inspection"]
                self.assertEqual(latest["result"], result)
                self.assertEqual(latest["error"] and latest["error"]["code"], code)
                self.assertEqual(latest["integration_candidates"], [])
        self.assertNotIn("/canary", self.site.hits)

    def test_duplicates_reinspection_and_authority(self):
        first = self.register("/storefront")
        self.app.state.websites.wait_idle()
        again = self.register("/storefront")
        self.assertEqual((again.status_code, again.json()["id"]), (200, first.json()["id"]))
        conflict = self.register("/storefront", "/openapi.json")
        self.assertEqual((conflict.status_code, conflict.json()["detail"]["code"]), (409, "website_already_registered"))
        website_id = first.json()["id"]
        redo = self.client.post(f"/v1/websites/{website_id}/inspections",
                                json={"descriptor": {"kind": "openapi", "url": self.url("/openapi.json")}}, headers=OPERATOR)
        self.assertEqual(redo.status_code, 202)
        self.app.state.websites.wait_idle()
        website = self.client.get(f"/v1/websites/{website_id}", headers=VIEWER).json()
        self.assertEqual((website["status"], len(website["inspections"])), ("integration_candidate", 2))
        by_viewer = self.register("/marketing", headers=VIEWER)
        self.assertEqual((by_viewer.status_code, by_viewer.json()["created_by"]), (202, "viewer_demo"))
        self.app.state.websites.wait_idle()
        redo_by_viewer = self.client.post(f"/v1/websites/{website_id}/inspections", json={}, headers=VIEWER)
        self.assertEqual(redo_by_viewer.status_code, 202)
        self.app.state.websites.wait_idle()
        self.assertEqual(self.register("/misleading", headers=AGENT).status_code, 403)
        self.assertEqual(self.client.post(f"/v1/websites/{website_id}/inspections", json={},
                                          headers=AGENT).status_code, 403)
        self.assertEqual(self.client.post("/v1/websites", json={"url": self.url("/misleading")}).status_code, 401)
        self.assertEqual(self.client.post(f"/v1/websites/{website_id}/inspections", json={}).status_code, 401)
        self.assertEqual(self.client.get(f"/v1/websites/{website_id}", headers=AGENT).status_code, 403)
        self.assertEqual(self.client.get(f"/v1/websites/{website_id}").status_code, 401)
        missing = self.client.get("/v1/websites/web_unknown", headers=VIEWER)
        self.assertEqual((missing.status_code, missing.json()["detail"]["code"]), (404, "website_not_found"))
        tenant_id = self.client.post("/v1/websites", json={"url": self.url("/x"), "tenant_id": "other_demo"},
                                     headers=OPERATOR)
        self.assertEqual(tenant_id.status_code, 422)

    def test_invalid_urls_are_rejected_without_a_record(self):
        for url in ("http://127.0.0.1:1/", "https://user:pw@shop.example/", "https://shop.example/?token=x",
                    "file:///etc/passwd", "https://shop.example:8443/"):
            with self.subTest(url=url):
                response = self.client.post("/v1/websites", json={"url": url}, headers=OPERATOR)
                self.assertEqual((response.status_code, response.json()["detail"]["code"]), (422, "invalid_url"))
        response = self.client.post("/v1/websites", json={"url": self.url("/storefront"), "descriptor": {
            "kind": "openapi", "url": self.url("/openapi.json") + "?token=secret"}}, headers=OPERATOR)
        self.assertEqual(response.json()["detail"]["code"], "invalid_descriptor_url")
        self.assertNotIn("secret", response.text)
        with self.app.state.store.tx() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM websites").fetchone()[0], 0)


class ServiceTests(FixtureCase):
    def service(self, **kwargs):
        store = Store(self.db)
        self.addCleanup(store.close)
        service = WebsiteService(store, policy=EgressPolicy.named("slice_a_fixture", (self.site.origin,)),
                                 implemented_kinds={"demo", "http"}, **kwargs)
        self.addCleanup(service.close)
        return store, service

    def blocking(self):
        release = threading.Event()
        self.addCleanup(release.set)
        def fetch(target, **kwargs):
            release.wait(5)
            return inspection.pinned_fetch(target, **kwargs)
        return release, fetch

    def test_websites_are_tenant_scoped(self):
        _, service = self.service()
        status, view = service.register(DEMO_PRINCIPALS["demo-operator-key"], self.url("/marketing"), None)
        self.assertEqual(status, 202)
        with self.assertRaises(Exception) as caught:
            service.get(OTHER_TENANT, view["id"])
        self.assertEqual(caught.exception.detail["code"], "website_not_found")
        with self.assertRaises(Exception) as caught:
            service.reinspect(OTHER_TENANT, view["id"], None)
        self.assertEqual(caught.exception.status_code, 404)
        status, other = service.register(OTHER_TENANT, self.url("/marketing"), None)
        self.assertEqual(status, 202)
        self.assertNotEqual(other["id"], view["id"])

    def test_per_tenant_inflight_and_hourly_limits(self):
        release, fetch = self.blocking()
        _, service = self.service(max_inflight_per_tenant=1, page_fetcher=fetch)
        actor = DEMO_PRINCIPALS["demo-operator-key"]
        service.register(actor, self.url("/marketing"), None)
        with self.assertRaises(Exception) as caught:
            service.register(actor, self.url("/storefront"), None)
        self.assertEqual((caught.exception.status_code, caught.exception.detail["code"]), (429, "inspection_limit_reached"))
        self.assertEqual(caught.exception.headers["Retry-After"], "5")
        self.assertEqual(service.register(OTHER_TENANT, self.url("/storefront"), None)[0], 202)
        release.set()
        service.wait_idle()
        _, hourly = self.service(max_per_hour_per_tenant=2)
        actor = replace(OTHER_TENANT, tenant_id="hourly_demo")
        hourly.register(actor, self.url("/a"), None)
        hourly.wait_idle()
        hourly.register(actor, self.url("/b"), None)
        hourly.wait_idle()
        with self.assertRaises(Exception) as caught:
            hourly.register(actor, self.url("/c"), None)
        self.assertEqual(caught.exception.status_code, 429)
        self.assertGreater(int(caught.exception.headers["Retry-After"]), 3000)

    def test_an_older_inspection_finishing_late_does_not_replace_the_latest_status(self):
        release, calls = threading.Event(), []
        self.addCleanup(release.set)
        def fetch(target, **kwargs):
            calls.append(target)
            if len(calls) == 1:
                release.wait(5)
            return inspection.pinned_fetch(target, **kwargs)
        _, service = self.service(page_fetcher=fetch)
        actor = DEMO_PRINCIPALS["demo-operator-key"]
        _, view = service.register(actor, self.url("/marketing"), None)
        deadline = time.monotonic() + 5
        while not calls and time.monotonic() < deadline:
            time.sleep(0.01)
        service.reinspect(actor, view["id"], self.url("/openapi.json"))
        while service.get(actor, view["id"])["latest_inspection"]["state"] != "completed" and time.monotonic() < deadline:
            time.sleep(0.02)
        release.set()
        service.wait_idle()
        website = service.get(actor, view["id"])
        self.assertEqual([i["state"] for i in website["inspections"]], ["completed", "completed"])
        self.assertEqual((website["status"], website["latest_inspection"]["result"]),
                         ("integration_candidate", "integration_candidate"))

    def test_interrupting_an_older_job_keeps_the_status_of_a_newer_request(self):
        _, service = self.service()
        now = datetime.now(timezone.utc)
        with service.repo.tx("maison_demo") as tx:
            tx.insert_website({"id": "web_1", "submitted_url": "u", "normalized_url": "u", "origin": "o",
                               "descriptor_url": None, "status": "inspecting", "created_at": now, "created_by": "p"})
            for job_id in ("insp_old", "insp_new"):
                tx.insert_inspection({"id": job_id, "website_id": "web_1", "descriptor_url": None, "state": "queued",
                                      "egress_profile": "public", "requested_at": now, "requested_by": "p"}, None)
            tx.start("insp_new", now, None)
            self.assertTrue(tx.interrupt("insp_old", "web_1", now, {}))
            self.assertEqual(tx.website("web_1")["status"], "inspecting")
            self.assertTrue(tx.interrupt("insp_new", "web_1", now, {}))
            self.assertEqual(tx.website("web_1")["status"], "unreachable")

    def test_duration_covers_the_descriptor_fetch_and_analysis(self):
        def slow_descriptor(target, **kwargs):
            time.sleep(0.3)
            return inspection.descriptor_fetch(target, **kwargs)
        _, service = self.service(descriptor_fetcher=slow_descriptor)
        actor = DEMO_PRINCIPALS["demo-operator-key"]
        _, view = service.register(actor, self.url("/storefront"), self.url("/openapi.json"))
        service.wait_idle()
        latest = service.get(actor, view["id"])["latest_inspection"]
        self.assertEqual(latest["descriptor_analysis"]["status"], "analyzed")
        self.assertGreaterEqual(latest["duration_ms"], 300)

    def test_unfinished_jobs_are_reported_interrupted_after_restart(self):
        release, fetch = self.blocking()
        store, service = self.service(page_fetcher=fetch)
        _, view = service.register(DEMO_PRINCIPALS["demo-operator-key"], self.url("/marketing"), None)
        restarted = WebsiteService(store, implemented_kinds={"http"})
        self.addCleanup(restarted.close)
        latest = restarted.get(DEMO_PRINCIPALS["demo-operator-key"], view["id"])["latest_inspection"]
        self.assertEqual((latest["state"], latest["error"]["code"]), ("interrupted", "inspection_interrupted"))
        release.set()
        service.wait_idle()
        latest = restarted.get(DEMO_PRINCIPALS["demo-operator-key"], view["id"])["latest_inspection"]
        self.assertEqual(latest["state"], "interrupted")

    def test_public_profile_never_reaches_fixture_origins(self):
        store = Store(self.db)
        self.addCleanup(store.close)
        service = WebsiteService(store, implemented_kinds={"http"})
        self.addCleanup(service.close)
        with self.assertRaises(Exception) as caught:
            service.register(DEMO_PRINCIPALS["demo-operator-key"], self.url("/storefront"), None)
        self.assertEqual(caught.exception.status_code, 422)
        self.assertEqual(self.site.hits, [])


class EgressConfigurationTests(TestCase):
    def test_only_named_configurations_with_loopback_origins_are_accepted(self):
        self.assertEqual(EgressPolicy.named("slice_a_fixture").fixture_origins, frozenset({"http://127.0.0.1:8091"}))
        for name, origins, demo in (("disabled", (), True), ("public", ("http://127.0.0.1:8091",), True),
                                    ("slice_a_fixture", (), False),
                                    ("slice_a_fixture", ("http://localhost:8091",), True),
                                    ("slice_a_fixture", ("https://127.0.0.1:8091",), True),
                                    ("slice_a_fixture", ("http://10.0.0.5:8091",), True),
                                    ("slice_a_fixture", ("http://127.0.0.1:8091/path",), True),
                                    ("slice_a_fixture", ("http://127.0.0.1",), True)):
            with self.subTest(name=name, origins=origins, demo=demo):
                with self.assertRaises(EgressConfigError):
                    EgressPolicy.named(name, origins, demo=demo)

    def test_gateway_refuses_an_unknown_egress_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(EgressConfigError):
                create_app(settings=replace(Settings(), db_path=os.path.join(tmp, "g.db"), website_egress="off"))

    def test_fixture_policy_only_widens_listed_origins(self):
        policy = EgressPolicy.named("slice_a_fixture", ("http://127.0.0.1:8091",))
        self.assertTrue(inspection.parse_destination("http://127.0.0.1:8091/x", policy).fixture)
        for url in ("http://127.0.0.1:8092/", "http://localhost:8091/", "http://127.0.0.1:8091/?q=1"):
            with self.subTest(url=url), self.assertRaises(inspection.WebsiteInspectionError):
                inspection.parse_destination(url, policy)
        with self.assertRaises(inspection.WebsiteInspectionError):
            inspection.parse_destination("http://127.0.0.1:8091/")


class BoundedDnsTests(TestCase):
    def test_lookups_beyond_their_deadline_hold_a_bounded_slot(self):
        release = threading.Event()
        def blocked(*args, **kwargs):
            release.wait(5)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        slots = threading.BoundedSemaphore(2)
        try:
            with patch.object(inspection, "_DNS_SLOTS", slots), patch.object(inspection, "TOTAL_SECONDS", 0.3):
                codes = [inspection.inspect_website("https://example.com/", resolver=blocked)["error"]["code"]
                         for _ in range(3)]
                self.assertEqual(codes, ["inspection_timeout", "inspection_timeout", "dns_unavailable"])
                self.assertLessEqual(sum(t.name == "afi-dns" for t in threading.enumerate()), 2)
        finally:
            release.set()
        for _ in range(50):
            if slots.acquire(blocking=False):
                break
            threading.Event().wait(0.05)
        else:
            self.fail("DNS slot was not released after the lookup finished")
