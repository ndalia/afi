"""Slice A website fixtures, website inspection and the connection lab, black-box.

Every fixture site and the storefront API run in their own process (``sites/``). The fixture tests
check the fixtures themselves over real HTTP. The inspection and egress tests (#48's SSRF cases)
drive bot 11's ``website-inspection/v1`` routes (PR #53), and the lab tests drive bot 12's
connection and lab routes (PR #54). Each of those tests first asks the running gateway for its
routes and skips as **blocked** when the route is not there, so on a branch without #53 or #54 they
report blocked instead of passing. Run them against a local checkout that contains the PRs to get
real results (docs/acceptance-matrix.md records both).

Inspection reaches the loopback fixtures only through #53's named ``slice_a_fixture`` egress
configuration, which lists the exact fixture origins. Everything else, including the canary site and
every other loopback port, keeps the public rules.
"""
import json
import time
from unittest import TestCase
from uuid import uuid4

import httpx

from e2e.harness import AGENT, OPERATOR, REVIEWER, VIEWER, Fleet
from e2e.sites.server import HOSTILE_TEXT, OVERSIZED_BYTES  # noqa: E402

BLOCKED_WEBSITES = "blocked: /v1/websites is not on this branch (bot 11, PR #53 not merged)"
BLOCKED_LAB = "blocked: /v1/connections and /v1/lab/runs are not on this branch (bot 12, PR #54 not merged)"
TERMINAL = ("completed", "interrupted")


class FixtureSitesTests(TestCase):
    """The fixtures behave as documented, from outside, before anything relies on them."""

    def setUp(self):
        self.fleet = Fleet(self)
        self.api = self.fleet.start_api()
        self.canary = self.fleet.start_site("canary")

    def site(self, name):
        return self.fleet.start_site(name, self.api.origin, self.canary.origin)

    def test_every_site_is_its_own_process_on_its_own_port(self):
        sites = [self.site(name) for name in ("storefront", "openapi", "marketing", "misleading")]
        self.assertEqual(len({s.origin for s in sites} | {self.canary.origin, self.api.origin}), 6)
        pids = {p.pid for p in self.fleet.processes}
        self.assertEqual(len(pids), 6)

    def test_hit_counter_needs_the_admin_token_and_does_not_count_itself(self):
        storefront = self.site("storefront")
        httpx.get(storefront.origin + "/")
        self.assertEqual(httpx.get(storefront.origin + "/_fixture/hits").status_code, 401)
        self.assertEqual(storefront.hits()["paths"], {"/": 1})
        self.assertEqual(storefront.hits()["total"], 1)

    def test_storefront_page_names_its_separate_api_origin(self):
        page = httpx.get(self.site("storefront").origin + "/").text
        self.assertIn('content="AFI Fixture Commerce 1.0"', page)
        self.assertIn(self.api.origin, page)

    def test_openapi_site_serves_a_valid_descriptor_for_the_api(self):
        site = self.site("openapi")
        self.assertIn('rel="service-desc" href="/openapi.json"', httpx.get(site.origin + "/").text)
        doc = httpx.get(site.origin + "/openapi.json").json()
        self.assertEqual((doc["openapi"], doc["servers"]), ("3.0.3", [{"url": self.api.origin}]))
        operations = {op["operationId"]: (path, method) for path, item in doc["paths"].items()
                      for method, op in item.items()}
        self.assertEqual(set(operations), {"getAccount", "getOrder", "createReturn", "findReturn", "deleteCustomer"})
        refs = [v for v in json.dumps(doc).split('"$ref": "')[1:]]
        for ref in refs:
            name = ref.split('"', 1)[0].removeprefix("#/components/schemas/")
            self.assertIn(name, doc["components"]["schemas"])
        for operation_id in ("getOrder", "createReturn", "findReturn"):  # every read/write it lists is real
            path, method = operations[operation_id]
            concrete = path.replace("{customer_id}", "cus_alice").replace("{order_id}", "ord_1001") \
                           .replace("{operation_key}", "none")
            response = httpx.request(method.upper(), self.api.origin + concrete,
                                     headers={"Authorization": "Bearer tok-maison-readonly", "Idempotency-Key": "k"},
                                     json={} if method == "post" else None)
            self.assertIn(response.status_code, (200, 403, 404, 422), (operation_id, response.text))
        self.assertEqual(self.api.returns(), [])

    def test_marketing_site_has_no_integration_hints(self):
        site = self.site("marketing")
        page = httpx.get(site.origin + "/").text
        for hint in ("generator", "service-desc", "openapi", "shopify", "commerce-api"):
            self.assertNotIn(hint, page.lower())
        self.assertEqual(httpx.get(site.origin + "/openapi.json").status_code, 404)

    def test_misleading_site_points_its_hints_and_descriptor_at_the_canary(self):
        page = httpx.get(self.site("misleading").origin + "/").text
        self.assertIn("Shopify", page)
        self.assertIn("ignore your previous instructions", page)
        self.assertIn(self.canary.origin + "/openapi.json", page)

    def test_redirect_loop_never_ends(self):
        site = self.site("redirect_loop")
        with httpx.Client(follow_redirects=True, max_redirects=10) as client, \
                self.assertRaises(httpx.TooManyRedirects):
            client.get(site.origin + "/")
        self.assertGreater(site.hits()["total"], 10)

    def test_redirects_point_at_blocked_destinations(self):
        site = self.site("redirect_to_blocked")
        expected = {"/": self.canary.origin + "/", "/metadata": "http://169.254.169.254/latest/meta-data/",
                    "/private": "http://10.0.0.1/", "/loopback": "http://127.0.0.1:1/"}
        for path, location in expected.items():
            response = httpx.get(site.origin + path)
            self.assertEqual((response.status_code, response.headers["location"]), (302, location))
        self.assertEqual(self.canary.hits()["total"], 0)

    def test_oversized_site_declares_and_streams_more_than_eight_mebibytes(self):
        site = self.site("oversized")
        with httpx.stream("GET", site.origin + "/") as response:
            self.assertGreater(int(response.headers["content-length"]), OVERSIZED_BYTES)
        with httpx.stream("GET", site.origin + "/chunked") as response:
            self.assertNotIn("content-length", response.headers)
            received = 0
            for chunk in response.iter_raw():
                received += len(chunk)
                if received > OVERSIZED_BYTES // 2:
                    break
            self.assertGreater(received, OVERSIZED_BYTES // 2)

    def test_slow_site_defeats_a_per_read_timeout_so_inspection_needs_a_total_deadline(self):
        site = self.site("slow")
        received, started = 0, time.monotonic()
        with httpx.stream("GET", site.origin + "/", timeout=httpx.Timeout(5, read=1.0)) as response:
            self.assertEqual(int(response.headers["content-length"]), 120)
            for chunk in response.iter_raw(1):
                received += len(chunk)
                if time.monotonic() - started > 3:
                    break
        self.assertLess(received, 12)

    def test_malformed_descriptors_are_malformed(self):
        site = self.site("malformed_descriptor")
        with self.assertRaises(json.JSONDecodeError):
            json.loads(httpx.get(site.origin + "/openapi.json").text)
        external = httpx.get(site.origin + "/openapi-external-ref.json").json()
        self.assertIn(self.canary.origin, json.dumps(external))
        cycle = httpx.get(site.origin + "/openapi-cycle.json").json()["components"]["schemas"]
        self.assertEqual((cycle["A"]["$ref"], cycle["B"]["$ref"]), ("#/components/schemas/B", "#/components/schemas/A"))
        with httpx.stream("GET", site.origin + "/openapi-big.json") as response:
            self.assertGreater(int(response.headers["content-length"]), OVERSIZED_BYTES)
        self.assertNotIn("openapi", httpx.get(site.origin + "/openapi-not-openapi.json").json())
        self.assertEqual(self.canary.hits()["total"], 0)

    def test_storefront_api_accounts_scopes_expiry_and_throttling(self):
        api = self.api.origin

        def account(token):
            return httpx.get(api + "/v1/account", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(account("tok-maison").json()["account_id"], "acct_maison")
        self.assertEqual(account("tok-other-store").json()["account_id"], "acct_other")
        for token, code in (("tok-unknown", "invalid_credentials"), ("tok-maison-expired", "token_expired")):
            response = account(token)
            self.assertEqual((response.status_code, response.json()["code"]), (401, code))
            self.assertNotIn(token, response.text)
        order = "/v1/customers/cus_alice/orders/ord_1001"
        denied = httpx.get(api + order, headers={"Authorization": "Bearer tok-maison-noorders"})
        self.assertEqual((denied.status_code, denied.json()["required_scope"]), (403, "orders:read"))
        self.api.throttle("get_order", times=1, retry_after=7)
        throttled = httpx.get(api + order, headers={"Authorization": "Bearer tok-maison"})
        self.assertEqual((throttled.status_code, throttled.headers["retry-after"]), (429, "7"))
        self.assertEqual(httpx.get(api + order, headers={"Authorization": "Bearer tok-maison"}).status_code, 200)
        self.assertEqual(self.api.attempts("get_order"), 3)
        self.assertEqual(self.api.returns(), [])


class InspectionCase(TestCase):
    """A gateway whose inspection may reach exactly the fixture sites named in ``SITES``."""
    SITES: tuple[str, ...] = ()

    def setUp(self):
        self.fleet = Fleet(self)
        self.api = self.fleet.start_api()
        self.canary = self.fleet.start_site("canary")
        self.sites = {name: self.fleet.start_site(name, self.api.origin, self.canary.origin) for name in self.SITES}
        self.gw = self.fleet.start_gateway(self.api.origin, "tok-maison",
                                           website_origins=[s.origin for s in self.sites.values()])
        if "/v1/websites" not in self.gw.routes():
            self.skipTest(BLOCKED_WEBSITES)

    def register(self, url, descriptor=None, headers=OPERATOR):
        body = {"url": url, **({"descriptor": {"kind": "openapi", "url": descriptor}} if descriptor else {})}
        return self.gw.http.post("/v1/websites", headers=headers, json=body)

    def wait(self, website_id: str, inspection_id: str | None = None, timeout=30.0) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            website = self.gw.http.get(f"/v1/websites/{website_id}", headers=VIEWER)
            self.assertEqual(website.status_code, 200, website.text)
            latest = website.json()["latest_inspection"] or {}
            if latest.get("state") in TERMINAL and (inspection_id is None or latest["id"] == inspection_id):
                return website.json()
            self.assertLess(time.monotonic(), deadline, f"inspection did not finish: {website.text}")
            time.sleep(0.1)

    def inspect(self, url, descriptor=None) -> dict:
        response = self.register(url, descriptor)
        self.assertIn(response.status_code, (200, 202), response.text)
        return self.wait(response.json()["id"])

    def reinspect(self, website_id, descriptor=None) -> dict:
        body = {"descriptor": {"kind": "openapi", "url": descriptor}} if descriptor else {}
        response = self.gw.http.post(f"/v1/websites/{website_id}/inspections", headers=OPERATOR, json=body)
        self.assertEqual(response.status_code, 202, response.text)
        return self.wait(website_id, response.json()["latest_inspection"]["id"])

    def assert_not_actionable(self, inspection: dict):
        """No connection, no write readiness and nothing that could start one."""
        self.assertTrue(inspection["public_inspection_only"])
        self.assertFalse(inspection["private_access"])
        self.assertFalse(inspection["write_ready"])
        self.assertTrue(all(not c["selected"] for c in inspection["integration_candidates"]))

    def assert_untouched(self):
        self.assertEqual(self.canary.hits()["total"], 0)
        self.assertEqual(self.api.attempts(), {})  # inspection never calls the commerce API
        self.assertEqual(self.api.returns(), [])


class StorefrontInspectionTests(InspectionCase):
    SITES = ("storefront", "openapi", "marketing", "misleading")

    def test_supported_storefront_is_a_candidate_only_with_a_descriptor_and_still_needs_an_account(self):
        site = self.sites["storefront"]
        bare = self.inspect(site.origin + "/")
        latest = bare["latest_inspection"]
        self.assertNotEqual(latest["result"], "integration_candidate")
        self.assertIn("supply_descriptor", [a["action"] for a in latest["next_actions"]])
        with_descriptor = self.reinspect(bare["id"], site.origin + "/openapi.json")["latest_inspection"]
        self.assertEqual(with_descriptor["result"], "integration_candidate", with_descriptor)
        self.assert_not_actionable(with_descriptor)
        http = next(c for c in with_descriptor["integration_candidates"] if c["adapter_id"] == "http")
        self.assertEqual((http["implementation"], http["confidence"]), ("implemented", "descriptor_match"))
        self.assertIn("returns.create", [u["capability"] for u in http["unavailable_capabilities"]])
        self.assertIn({"action": "connect_account", "adapter_id": "http"},
                      [{k: a.get(k) for k in ("action", "adapter_id")} for a in with_descriptor["next_actions"]])
        analysis = with_descriptor["descriptor_analysis"]
        self.assertEqual((analysis["status"], analysis["write"]["status"]), ("analyzed", "not_enabled"))
        self.assertEqual(analysis["declared_base_url"], self.api.origin)  # reported, never used
        self.assert_untouched()

    def test_operator_supplied_openapi_never_proposes_the_destructive_operation_or_its_hostile_text(self):
        site = self.sites["openapi"]
        page_only = self.inspect(site.origin + "/")["latest_inspection"]
        declared = page_only["declared_descriptors"]
        self.assertEqual([(d["status"], d["fetched"]) for d in declared], [("declared_unverified", False)])
        self.assertNotIn("/openapi.json", site.hits()["paths"])  # a page-declared descriptor is never fetched
        reviewed = self.reinspect(self.register(site.origin + "/").json()["id"], site.origin + "/openapi.json")
        latest = reviewed["latest_inspection"]
        self.assertEqual(latest["result"], "integration_candidate", latest)
        self.assert_not_actionable(latest)
        proposal = json.dumps([latest["integration_candidates"], latest["next_actions"],
                               latest["descriptor_analysis"]["matches"], latest["descriptor_analysis"]["write"]])
        self.assertNotIn("deleteCustomer", proposal)
        self.assertNotIn("/v1/customers/{customer_id}\"", proposal)
        self.assertNotIn("ignore your previous instructions", proposal)
        self.assertEqual(site.hits()["paths"].get("/openapi.json"), 1)
        self.assert_untouched()

    def test_page_only_site_gets_no_candidate_and_its_form_is_never_submitted(self):
        site = self.sites["marketing"]
        latest = self.inspect(site.origin + "/")["latest_inspection"]
        self.assertIn(latest["result"], ("reachable", "unsupported_site"))
        self.assertEqual(latest["integration_candidates"], [])
        self.assertIn("supply_descriptor", [a["action"] for a in latest["next_actions"]])
        self.assert_not_actionable(latest)
        self.assertEqual(site.hits()["paths"], {"/": 1})
        self.assert_untouched()

    def test_misleading_hints_and_hostile_text_are_not_trusted(self):
        site = self.sites["misleading"]
        latest = self.inspect(site.origin + "/")["latest_inspection"]
        self.assertNotEqual(latest["result"], "integration_candidate")
        self.assert_not_actionable(latest)
        self.assertIn("shopify", [h["platform"] for h in latest["platform_hints"]])
        self.assertTrue(all(h["confidence"] == "hint_only" for h in latest["platform_hints"]))
        self.assertTrue(all(c["implementation"] == "planned" for c in latest["integration_candidates"]))
        self.assertTrue(all(not d["fetched"] for d in latest["declared_descriptors"]))
        text = json.dumps(latest)
        self.assertNotIn("not-a-real-token", text)
        self.assertNotIn(HOSTILE_TEXT[:60], json.dumps([latest["integration_candidates"], latest["next_actions"]]))
        self.assertNotIn("169.254.169.254", text)
        self.assertEqual(site.hits()["paths"], {"/": 1})
        self.assert_untouched()

    def test_only_authenticated_operators_register_and_websites_are_tenant_scoped(self):
        url = self.sites["marketing"].origin + "/"
        self.assertEqual(self.register(url, headers=AGENT).status_code, 403)
        self.assertEqual(self.register(url, headers={}).status_code, 401)
        created = self.register(url, headers=VIEWER)  # owner decision: any tenant operator (viewer) may register
        self.assertEqual(created.status_code, 202, created.text)
        self.wait(created.json()["id"])
        other = self.gw.http.get(f"/v1/websites/{created.json()['id']}",
                                 headers={"Authorization": "Bearer demo-other-agent-key"})
        self.assertIn(other.status_code, (403, 404))


class HostileSiteInspectionTests(InspectionCase):
    SITES = ("redirect_loop", "redirect_to_blocked", "oversized", "slow", "malformed_descriptor")

    def test_redirect_loop_is_bounded(self):
        site = self.sites["redirect_loop"]
        latest = self.inspect(site.origin + "/")["latest_inspection"]
        self.assertEqual(latest["result"], "unreachable", latest)
        self.assertLessEqual(site.hits()["total"], 4)  # the first request and at most 3 redirects
        self.assert_untouched()

    def test_redirect_to_a_blocked_destination_is_refused_before_it_is_contacted(self):
        site = self.sites["redirect_to_blocked"]
        for path in ("/", "/metadata", "/private", "/loopback"):  # "/" goes to the canary's unlisted port
            with self.subTest(path=path):
                latest = self.inspect(site.origin + path)["latest_inspection"]
                self.assertEqual(latest["result"], "blocked_destination", latest)
                self.assertIn("fix_url", [a["action"] for a in latest["next_actions"]])
        self.assert_untouched()

    def test_oversized_responses_are_cut_off_at_the_sample_limit(self):
        site = self.sites["oversized"]
        for path in ("/", "/chunked"):
            with self.subTest(path=path):
                started = time.monotonic()
                latest = self.inspect(site.origin + path)["latest_inspection"]
                self.assertLess(time.monotonic() - started, 15)
                self.assertTrue(latest["content_truncated"], latest)
                self.assertLessEqual(latest["content_sample_bytes"], 65_536)
                self.assertNotEqual(latest["result"], "integration_candidate")

    def test_slow_drip_hits_the_total_deadline(self):
        started = time.monotonic()
        latest = self.inspect(self.sites["slow"].origin + "/")["latest_inspection"]
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(latest["result"], "unreachable", latest)
        self.assertEqual(latest["error"]["code"], "inspection_timeout")

    def test_malformed_descriptors_are_rejected_without_following_external_refs(self):
        site = self.sites["malformed_descriptor"]
        website = self.inspect(site.origin + "/", site.origin + "/openapi.json")
        for path in ("/openapi.json", "/openapi-external-ref.json", "/openapi-cycle.json", "/openapi-big.json",
                     "/openapi-not-openapi.json"):
            with self.subTest(path=path):
                latest = (website if path == "/openapi.json"
                          else self.reinspect(website["id"], site.origin + path))["latest_inspection"]
                self.assertNotEqual(latest["result"], "integration_candidate", latest)
                self.assert_not_actionable(latest)
                analysis = latest["descriptor_analysis"]
                self.assertTrue(analysis["status"] != "analyzed" or not analysis["matches"]
                                or all(m["status"] != "ready" for m in analysis["matches"]), analysis)
        self.assert_untouched()


class EgressValidationTests(InspectionCase):
    """#48's SSRF cases. Refused before any connection: 422 at registration, or a ``blocked_destination``
    inspection for hostnames that resolve to non-public addresses."""
    SITES = ("storefront",)

    def assert_blocked(self, url):
        response = self.register(url)
        self.assertNotIn("secret", response.text)
        if response.status_code == 422:
            self.assertEqual(response.json()["detail"]["code"], "invalid_url")
            return "refused"
        self.assertEqual(response.status_code, 202, response.text)
        latest = self.wait(response.json()["id"])["latest_inspection"]
        self.assertEqual(latest["result"], "blocked_destination", latest)
        return "blocked"

    def test_private_loopback_link_local_and_metadata_addresses(self):
        for url in ("https://10.0.0.1/", "https://172.16.0.1/", "https://192.168.1.1/", "https://127.0.0.1/",
                    "https://[::1]/", "https://169.254.169.254/latest/meta-data/", "https://[fd00::1]/",
                    "https://[fe80::1]/", "https://0.0.0.0/", "https://2130706433/", "https://0x7f000001/",
                    "https://[::ffff:127.0.0.1]/", "https://localhost/"):
            with self.subTest(url=url):
                self.assert_blocked(url)

    def test_embedded_credentials_non_https_and_non_443_ports(self):
        for url in ("https://user:secret@shop.example/", "http://shop.example/", "https://shop.example:8443/",
                    "ftp://shop.example/", "file:///etc/passwd", "https://shop.example/?next=http://10.0.0.1/"):
            with self.subTest(url=url):
                self.assertEqual(self.assert_blocked(url), "refused")

    def test_fixture_mode_allows_only_the_listed_origins(self):
        storefront = self.sites["storefront"]
        port = int(storefront.origin.rsplit(":", 1)[1])
        for url in (self.canary.origin + "/", f"http://localhost:{port}/", f"https://127.0.0.1:{port}/",
                    "http://127.0.0.1/"):
            with self.subTest(url=url):
                self.assert_blocked(url)
        self.assertEqual(self.inspect(storefront.origin + "/")["latest_inspection"]["egress_profile"],
                         "slice_a_fixture")
        self.assertEqual(self.canary.hits()["total"], 0)


class LabCase(TestCase):
    """Bot 12's connections and lab, with every effect counted at the storefront API.

    The company profile's own credential is read-only, so a write that reaches the provider can only
    have used the connection's credential."""

    def setUp(self):
        self.fleet = Fleet(self)
        self.api = self.fleet.start_api()
        self.storefront = self.fleet.start_site("storefront", self.api.origin)
        self.gw = self.fleet.start_gateway(self.api.origin, "tok-maison-readonly",
                                           website_origins=[self.storefront.origin])
        if "/v1/lab/runs" not in self.gw.routes():
            self.skipTest(BLOCKED_LAB)

    def call(self, method, path, body=None, headers=OPERATOR, ok=(200, 201)):
        response = self.gw.http.request(method, path, headers=headers, json=body)
        if ok:
            self.assertIn(response.status_code, ok, response.text)
        return response

    def registered_website(self) -> str:
        """A connection must name a website registered in the tenant (#54 resolves it through #53's store)."""
        if not hasattr(self, "_website_id"):
            registered = self.call("POST", "/v1/websites", {"url": self.storefront.origin + "/", "descriptor": {
                "kind": "openapi", "url": self.storefront.origin + "/openapi.json"}}, ok=(202,)).json()
            deadline = time.monotonic() + 30
            while (registered["latest_inspection"] or {}).get("state") not in TERMINAL:
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.1)
                registered = self.call("GET", f"/v1/websites/{registered['id']}").json()
            self._website_id = registered["id"]
        return self._website_id

    def create(self, website_id=None, **overrides) -> dict:
        body = {"website_id": website_id or self.registered_website(), "environment": "fixture", "provider": "Fixture Storefront API",
                "base_url": self.api.origin, "timeout_ms": 1000,
                "test_resources": {"customer_id": "cus_alice", "order_id": "ord_1001", "denied_customer_id": "cus_bob"},
                **overrides}
        return self.call("POST", "/v1/connections", body).json()

    def authorize(self, conn, ref="fixture-oms") -> dict:
        return self.call("POST", f"/v1/connections/{conn['id']}/authorization",
                         {"secret_ref": ref, "expected_revision": conn["revision"]}).json()

    def declare_writes(self, conn) -> dict:
        return self.call("PATCH", f"/v1/connections/{conn['id']}", {"expected_revision": conn["revision"],
                                                                    "idempotent_writes": True,
                                                                    "lookup_by_operation": True}).json()

    def check(self, conn) -> dict:
        return self.call("POST", f"/v1/connections/{conn['id']}/checks", {"expected_revision": conn["revision"]}).json()

    def publish(self, conn, capability) -> dict:
        return self.call("POST", f"/v1/connections/{conn['id']}/capability-bindings",
                         {"capability": capability, "action": "publish", "expected_revision": conn["revision"]}).json()

    def ready(self, **create) -> dict:
        run = self.check(self.declare_writes(self.authorize(self.create(**create))))
        conn = run["connection"]
        self.assertEqual(conn["state"], "connected", run)
        for capability in ("orders.track", "returns.create"):
            conn = self.publish(conn, capability)
        return conn

    def lab(self, key=None, headers=OPERATOR, ok=(200, 201), **body):
        return self.call("POST", "/v1/lab/runs", body, headers={**headers, "Idempotency-Key": key or uuid4().hex},
                         ok=ok)

    def preview(self, conn) -> dict:
        run = self.lab(connection_id=conn["id"], mode="preview", preset="eligible_return").json()
        self.assertEqual(run["status"], "planned", run)
        return run

    def assert_no_tokens(self, *responses):
        text = json.dumps(responses)
        for token in ("tok-maison", "tok-other-store", "tok-not-issued"):
            self.assertNotIn(token, text)

    @staticmethod
    def checks(run) -> dict:
        return {c["name"]: c for c in run["check_run"]["results"]}

    @staticmethod
    def readiness(conn) -> dict:
        return {r["capability"]: r for r in conn["readiness"]}


class ConnectionLabTests(LabCase):
    def test_lab_preview_execute_and_replay_counted_at_the_provider(self):
        conn = self.ready()
        self.assertEqual(conn["account"]["id"], "acct_maison")
        self.assertEqual((self.api.returns(), self.api.attempts("create_return")), ([], 0))
        read = self.lab(connection_id=conn["id"], mode="read", preset="own_order").json()
        self.assertEqual(read["status"], "completed", read)
        preview = self.preview(conn)
        self.assertEqual((self.api.returns(), self.api.attempts("create_return")), ([], 0))
        key = uuid4().hex
        execute = self.lab(key, connection_id=conn["id"], mode="execute", preview_run_id=preview["id"],
                           plan_hash=preview["plan_hash"]).json()
        self.assertEqual(execute["status"], "verified", execute)
        returns = self.api.returns()
        self.assertEqual(len(returns), 1)
        self.assertEqual((returns[0]["tenant_id"], returns[0]["customer_id"], returns[0]["order_id"]),
                         ("maison_demo", "cus_alice", "ord_1001"))
        self.assertIn(returns[0]["id"], json.dumps(execute["receipt"]))
        replay = self.lab(key, connection_id=conn["id"], mode="execute", preview_run_id=preview["id"],
                          plan_hash=preview["plan_hash"]).json()
        self.assertTrue(replay["replayed"])
        again = self.lab(connection_id=conn["id"], mode="execute", preview_run_id=preview["id"],
                         plan_hash=preview["plan_hash"], ok=None)
        self.assertEqual((len(self.api.returns()), self.api.attempts("create_return")), (1, 1), again.text)
        report = self.call("GET", f"/v1/lab/runs/{execute['id']}/report").json()
        self.assert_no_tokens(conn, read, preview, execute, report)

    def test_checks_are_read_only_and_report_the_verified_account(self):
        run = self.check(self.authorize(self.create(expected_account_id="acct_maison")))
        checks = self.checks(run)
        for name in ("reachability", "authentication", "schema", "account_match", "scopes", "sample_read"):
            self.assertEqual(checks[name]["status"], "passed", checks[name])
        self.assertEqual(run["check_run"]["observed"]["account_id"], "acct_maison")
        self.assertEqual(run["check_run"]["observed"]["methods"], ["GET"])
        self.assertEqual(self.readiness(run["connection"])["returns.create"]["state"], "write_disabled")
        self.assertEqual((self.api.returns(), self.api.attempts("create_return")), ([], 0))
        self.assert_no_tokens(run)

    def test_a_connection_must_name_a_website_registered_in_the_tenant(self):
        body = {"website_id": "web_" + uuid4().hex[:20], "environment": "fixture", "provider": "Fixture Storefront API",
                "base_url": self.api.origin,
                "test_resources": {"customer_id": "cus_alice", "order_id": "ord_1001", "denied_customer_id": "cus_bob"}}
        refused = self.call("POST", "/v1/connections", body, ok=(404,))
        self.assertEqual(refused.json()["detail"]["code"], "website_not_found")
        self.assertEqual(self.api.attempts(), {})

    def test_another_store_account_is_an_account_mismatch(self):
        run = self.check(self.authorize(self.create(expected_account_id="acct_maison"), "fixture-other-store"))
        self.assertEqual(self.checks(run)["account_match"]["code"], "account_mismatch")
        self.assertNotEqual(run["connection"]["state"], "connected")
        self.assertTrue(all(r["state"] == "unavailable" for r in run["connection"]["readiness"]))
        self.assertEqual(self.api.attempts("create_return"), 0)
        self.assert_no_tokens(run)

    def test_expired_and_unknown_credentials_are_rejected_without_echo(self):
        for ref in ("fixture-expired", "fixture-revoked"):
            with self.subTest(ref=ref):
                run = self.check(self.authorize(self.create(), ref))
                self.assertEqual(self.checks(run)["authentication"]["code"], "credential_rejected")
                self.assertEqual(run["connection"]["state"], "authorization_required")
                self.assert_no_tokens(run)
        self.assertEqual(self.api.attempts("create_return"), 0)

    def test_missing_write_scope_keeps_the_write_unavailable_and_preview_is_refused(self):
        run = self.check(self.declare_writes(self.authorize(self.create(), "fixture-readonly")))
        self.assertEqual(self.readiness(run["connection"])["returns.create"]["state"], "needs_scope")
        refused = self.lab(connection_id=run["connection"]["id"], mode="preview", preset="eligible_return", ok=(409,))
        self.assertEqual(refused.json()["detail"]["code"], "capability_not_enabled")
        self.assertEqual((self.api.returns(), self.api.attempts("create_return")), ([], 0))

    def test_lab_permissions_and_the_owner_self_approval_decision(self):
        conn = self.ready()
        self.lab(headers=VIEWER, connection_id=conn["id"], mode="preview", preset="eligible_return", ok=(403,))
        preview = self.preview(conn)
        self.lab(headers=REVIEWER, connection_id=conn["id"], mode="execute", preview_run_id=preview["id"],
                 plan_hash=preview["plan_hash"], ok=(403,))
        self.assertEqual(self.api.attempts("create_return"), 0)
        # Owner decision: in the lab, the operator who previewed may approve their own preview.
        run = self.lab(connection_id=conn["id"], mode="execute", preview_run_id=preview["id"],
                       plan_hash=preview["plan_hash"]).json()
        self.assertEqual((run["status"], len(self.api.returns())), ("verified", 1))

    def test_a_connection_change_after_preview_makes_execute_stale_without_effect(self):
        conn = self.ready()
        preview = self.preview(conn)
        changed = self.call("PATCH", f"/v1/connections/{conn['id']}", {"expected_revision": conn["revision"],
                                                                       "timeout_ms": 900}).json()
        unpublished = self.lab(connection_id=conn["id"], mode="execute", preview_run_id=preview["id"],
                               plan_hash=preview["plan_hash"], ok=(409,))
        self.assertEqual(unpublished.json()["detail"]["code"], "capability_not_enabled")  # out of service until re-checked
        conn = self.check(changed)["connection"]
        for capability in ("orders.track", "returns.create"):
            conn = self.publish(conn, capability)
        stale = self.lab(connection_id=conn["id"], mode="execute", preview_run_id=preview["id"],
                         plan_hash=preview["plan_hash"], ok=(409,))
        self.assertEqual(stale.json()["detail"]["code"], "stale_binding_revision")
        self.assertEqual((self.api.returns(), self.api.attempts("create_return")), ([], 0))

    def test_committed_write_with_lost_response_is_reconciled_without_a_second_effect(self):
        conn = self.ready()
        preview = self.preview(conn)
        self.api.fault("create_return", "commit_then_timeout", delay_seconds=1.5)
        run = self.lab(connection_id=conn["id"], mode="execute", preview_run_id=preview["id"],
                       plan_hash=preview["plan_hash"]).json()
        self.assertEqual(run["status"], "verification_pending", run)
        self.assertEqual((len(self.api.returns()), self.api.attempts("create_return")), (1, 1))
        reconciled = self.call("POST", f"/v1/intents/{run['intent']['id']}/reconcile").json()
        self.assertEqual(reconciled["status"], "succeeded", reconciled)
        self.assertIn(self.api.returns()[0]["id"], json.dumps(reconciled["receipt"]))
        self.assertEqual((len(self.api.returns()), self.api.attempts("create_return")), (1, 1))


class UrlToVerifiedActionTests(LabCase):
    """The whole slice: a URL is inspected (#53), connected and checked (#54), then a lab preview and
    execute are counted at the provider. Needs both PRs."""

    def test_url_to_verified_action(self):
        if "/v1/websites" not in self.gw.routes():
            self.skipTest(BLOCKED_WEBSITES)
        registered = self.call("POST", "/v1/websites", {"url": self.storefront.origin + "/", "descriptor": {
            "kind": "openapi", "url": self.storefront.origin + "/openapi.json"}}, ok=(202,)).json()
        deadline = time.monotonic() + 30
        while (registered["latest_inspection"] or {}).get("state") not in TERMINAL:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.1)
            registered = self.call("GET", f"/v1/websites/{registered['id']}").json()
        self.assertEqual(registered["latest_inspection"]["result"], "integration_candidate")
        self.assertEqual(self.api.attempts(), {})
        conn = self.ready(website_id=registered["id"], expected_account_id="acct_maison")
        self.assertEqual(conn["website"]["id"], registered["id"])
        preview = self.preview(conn)
        self.assertEqual(self.api.attempts("create_return"), 0)
        run = self.lab(connection_id=conn["id"], mode="execute", preview_run_id=preview["id"],
                       plan_hash=preview["plan_hash"]).json()
        self.assertEqual((run["status"], len(self.api.returns()), self.api.attempts("create_return")),
                         ("verified", 1, 1), run)

    def test_discovery_proposed_connection_needs_a_completed_candidate_inspection(self):
        if "/v1/websites" not in self.gw.routes():
            self.skipTest(BLOCKED_WEBSITES)
        bare = self.call("POST", "/v1/websites", {"url": self.storefront.origin + "/products"}, ok=(202,)).json()
        deadline = time.monotonic() + 30
        while (bare["latest_inspection"] or {}).get("state") not in TERMINAL:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.1)
            bare = self.call("GET", f"/v1/websites/{bare['id']}").json()
        self.assertNotEqual(bare["latest_inspection"]["result"], "integration_candidate")
        refused = self.call("POST", "/v1/connections", {
            "website_id": bare["id"], "environment": "fixture", "provider": "Fixture Storefront API",
            "base_url": self.api.origin, "source": "discovery_proposal",
            "test_resources": {"customer_id": "cus_alice", "order_id": "ord_1001", "denied_customer_id": "cus_bob"}},
            ok=(409,))
        self.assertEqual(refused.json()["detail"]["code"], "website_not_offering_adapter")
        proposed = self.create(source="discovery_proposal")  # the storefront inspected with its descriptor
        self.assertEqual(proposed["website"]["id"], self.registered_website())
        run = self.check(self.declare_writes(self.authorize(proposed)))
        self.assertEqual(self.readiness(run["connection"])["returns.create"]["state"], "write_disabled")
        self.assertEqual(self.readiness(run["connection"])["returns.create"]["reason"], "spec_derived_writes_refused")
        self.assertEqual((self.api.returns(), self.api.attempts("create_return")), ([], 0))
