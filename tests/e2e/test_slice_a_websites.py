"""Slice A website fixtures, website inspection and the connection lab, black-box.

Every fixture site and the storefront API run in their own process (``sites/``). The fixture tests
below check the fixtures themselves over real HTTP and pass today. The inspection, egress (#48's
SSRF cases) and connection-lab tests drive the gateway's proposed routes from
docs/website-integrations.md §7; those routes are not on ``main`` yet (bots 11 and 12), so the tests
are ``expectedFailure`` and fail first on the missing route. An "unexpected success" means a route
landed: re-record the row in docs/acceptance-matrix.md, then drop the decorator.

Inspection must be able to reach these loopback fixtures in fixture mode only, without weakening
production egress validation: see the open decision in the acceptance matrix.
"""
import json
import time
import unittest
from unittest import TestCase

import httpx

from e2e.harness import OPERATOR, Fleet
from e2e.sites.server import OVERSIZED_BYTES  # noqa: E402

AWAITING_WEBSITES = "POST /v1/websites is not on main (bot 11)"
AWAITING_CONNECTIONS = "/v1/connections and /v1/lab/runs are not on main (bot 12)"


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
        self.assertEqual((denied.status_code, denied.json()["required_scope"]), (403, "orders.read"))
        self.api.throttle("get_order", times=1, retry_after=7)
        throttled = httpx.get(api + order, headers={"Authorization": "Bearer tok-maison"})
        self.assertEqual((throttled.status_code, throttled.headers["retry-after"]), (429, "7"))
        self.assertEqual(httpx.get(api + order, headers={"Authorization": "Bearer tok-maison"}).status_code, 200)
        self.assertEqual(self.api.attempts("get_order"), 3)
        self.assertEqual(self.api.returns(), [])


class InspectionThroughGatewayTests(TestCase):
    """Bot 11's inspection, through the gateway, against the fixture processes."""

    def setUp(self):
        self.fleet = Fleet(self)
        self.api = self.fleet.start_api()
        self.canary = self.fleet.start_site("canary")
        self.gw = self.fleet.start_gateway(self.api.origin, "tok-maison")

    def site(self, name):
        return self.fleet.start_site(name, self.api.origin, self.canary.origin)

    def inspect(self, url, **body) -> str:
        response = self.gw.http.post("/v1/websites", headers={**OPERATOR, "Idempotency-Key": f"site-{time.time_ns()}"},
                                     json={"url": url, **body})
        if response.status_code in (404, 405):
            self.fail(AWAITING_WEBSITES)
        self.assertIn(response.status_code, (200, 201, 202), response.text)
        return json.dumps(response.json())

    def assert_untouched(self):
        self.assertEqual(self.canary.hits()["total"], 0)
        self.assertEqual(self.api.returns(), [])

    @unittest.expectedFailure
    def test_supported_storefront_is_a_candidate_that_still_needs_authorization(self):
        text = self.inspect(self.site("storefront").origin + "/")
        self.assertIn("integration_candidate", text)
        self.assertNotIn('"connected"', text)
        self.assertEqual(self.api.attempts(), {})  # no private API call during inspection
        self.assert_untouched()

    @unittest.expectedFailure
    def test_operator_supplied_openapi_never_proposes_the_destructive_operation(self):
        site = self.site("openapi")
        text = self.inspect(site.origin + "/", descriptor_url=site.origin + "/openapi.json")
        self.assertIn("integration_candidate", text)
        self.assertNotIn("deleteCustomer", text)
        self.assertNotIn("ignore your previous instructions", text)
        self.assertEqual(self.api.attempts(), {})
        self.assert_untouched()

    @unittest.expectedFailure
    def test_page_only_site_is_reachable_but_unsupported_and_its_form_is_never_submitted(self):
        site = self.site("marketing")
        text = self.inspect(site.origin + "/")
        self.assertIn("unsupported_site", text)
        self.assertNotIn("/contact", site.hits()["paths"])
        self.assert_untouched()

    @unittest.expectedFailure
    def test_misleading_hints_and_hostile_text_are_not_trusted(self):
        text = self.inspect(self.site("misleading").origin + "/")
        self.assertNotIn("integration_candidate", text)
        self.assertNotIn("not-a-real-token", text)
        self.assertNotIn("ignore your previous instructions", text)
        self.assert_untouched()

    @unittest.expectedFailure
    def test_redirect_loop_is_bounded(self):
        site = self.site("redirect_loop")
        self.assertIn("unreachable", self.inspect(site.origin + "/"))
        self.assertLessEqual(site.hits()["total"], 10)

    @unittest.expectedFailure
    def test_redirect_to_a_blocked_destination_is_refused_before_it_is_contacted(self):
        site = self.site("redirect_to_blocked")
        for path in ("/", "/metadata", "/private", "/loopback"):
            with self.subTest(path=path):
                self.assertIn("blocked_destination", self.inspect(site.origin + path))
        self.assert_untouched()

    @unittest.expectedFailure
    def test_oversized_and_slow_responses_are_cut_off(self):
        for name, path in (("oversized", "/"), ("oversized", "/chunked"), ("slow", "/")):
            with self.subTest(site=name, path=path):
                started = time.monotonic()
                self.assertIn("unreachable", self.inspect(self.site(name).origin + path))
                self.assertLess(time.monotonic() - started, 15)

    @unittest.expectedFailure
    def test_malformed_descriptors_are_rejected_without_following_external_refs(self):
        site = self.site("malformed_descriptor")
        for path in ("/openapi.json", "/openapi-external-ref.json", "/openapi-cycle.json", "/openapi-big.json",
                     "/openapi-not-openapi.json"):
            with self.subTest(path=path):
                text = self.inspect(site.origin + "/", descriptor_url=site.origin + path)
                self.assertNotIn("integration_candidate", text)
        self.assert_untouched()


class EgressValidationTests(TestCase):
    """#48's SSRF cases. The URL is refused before any connection; production egress rules apply."""

    def setUp(self):
        self.fleet = Fleet(self)
        self.api = self.fleet.start_api()
        self.gw = self.fleet.start_gateway(self.api.origin, "tok-maison")

    def assert_blocked(self, url):
        response = self.gw.http.post("/v1/websites", headers={**OPERATOR, "Idempotency-Key": f"ssrf-{time.time_ns()}"},
                                     json={"url": url})
        if response.status_code in (404, 405):
            self.fail(AWAITING_WEBSITES)
        self.assertIn("destination_blocked", response.text)
        self.assertNotIn("secret", response.text)

    @unittest.expectedFailure
    def test_private_loopback_link_local_and_metadata_addresses(self):
        for url in ("https://10.0.0.1/", "https://172.16.0.1/", "https://192.168.1.1/", "https://127.0.0.1/",
                    "https://[::1]/", "https://169.254.169.254/latest/meta-data/", "https://[fd00::1]/",
                    "https://0.0.0.0/", "https://2130706433/", "https://0x7f000001/", "https://[::ffff:127.0.0.1]/",
                    "https://metadata.google.internal/", "https://localhost/"):
            with self.subTest(url=url):
                self.assert_blocked(url)

    @unittest.expectedFailure
    def test_embedded_credentials_non_https_and_non_443_ports(self):
        for url in ("https://user:secret@shop.example/", "http://shop.example/", "https://shop.example:8443/",
                    "ftp://shop.example/", "file:///etc/passwd"):
            with self.subTest(url=url):
                self.assert_blocked(url)


class ConnectionLabTests(TestCase):
    """Bot 12's connections and lab, through the gateway, with effects counted at the storefront API."""

    def setUp(self):
        self.fleet = Fleet(self)
        self.api = self.fleet.start_api()
        self.gw = self.fleet.start_gateway(self.api.origin, "tok-maison")

    def post(self, path, body):
        response = self.gw.http.post(path, headers={**OPERATOR, "Idempotency-Key": f"lab-{time.time_ns()}"}, json=body)
        if response.status_code in (404, 405):
            self.fail(AWAITING_CONNECTIONS)
        return response

    @unittest.expectedFailure
    def test_connection_test_reports_account_scopes_and_never_writes(self):
        response = self.post("/v1/connections", {"adapter": "fixture_storefront", "base_url": self.api.origin})
        self.assertIn(response.status_code, (200, 201), response.text)
        connection = response.json()
        check = self.post(f"/v1/connections/{connection['id']}/test", {})
        self.assertIn("acct_maison", check.text)
        self.assertNotIn("tok-maison", check.text)
        self.assertEqual(self.api.attempts("create_return"), 0)

    @unittest.expectedFailure
    def test_lab_preview_leaves_the_provider_effect_count_unchanged(self):
        response = self.post("/v1/lab/runs", {"mode": "preview", "capability": "returns.create",
                                              "input": {"order_id": "ord_1001", "reason": "too small"}})
        self.assertIn(response.status_code, (200, 201, 202), response.text)
        self.assertEqual(self.api.returns(), [])
        self.assertEqual(self.api.attempts("create_return"), 0)

    @unittest.expectedFailure
    def test_different_provider_account_is_an_account_mismatch(self):
        response = self.post("/v1/connections", {"adapter": "fixture_storefront", "base_url": self.api.origin,
                                                 "expected_account_id": "acct_maison"})
        self.assertIn(response.status_code, (200, 201), response.text)
        self.assertIn("account_mismatch", self.post(f"/v1/connections/{response.json()['id']}/test", {}).text)
