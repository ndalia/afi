import unittest

from fastapi import HTTPException

from gateway.auth import DEMO_PRINCIPALS, Principal
from gateway.connections import InspectionWebsites
from gateway.connections.schemas import ConnectionCreate
from gateway.connections.websites import NoWebsites, from_inspection_record
from tests.connections.harness import OPERATOR, RESOURCES, LabHarness


def record(actions):
    return {"schema_version": "website-inspection/v1", "id": "web_abc123", "submitted_url": "https://shop.example",
            "normalized_url": "https://shop.example/", "origin": "https://shop.example", "descriptor_url": None,
            "status": "integration_candidate", "created_at": "t", "created_by": "operator_demo", "inspected_at": "t",
            "latest_inspection": {"id": "insp_1", "state": "completed", "result": "integration_candidate",
                                  "next_actions": actions}, "inspections": []}


class WebsiteContractTest(unittest.TestCase):
    def test_reads_connect_account_actions(self):
        ref = from_inspection_record("maison_demo", record([
            {"action": "connect_account", "adapter_id": "http", "message": "m"},
            {"action": "supply_descriptor", "url": None, "message": "m"}]))
        self.assertTrue(ref.verified)
        self.assertEqual(ref.connect_adapters, ("http",))
        self.assertEqual(ref.view()["origin"], "https://shop.example")
        with self.assertRaises(ValueError):
            from_inspection_record("maison_demo", {**record([]), "schema_version": "other"})

    def test_only_a_completed_integration_candidate_offers_connect_account(self):
        actions = [{"action": "connect_account", "adapter_id": "http", "message": "m"}]
        for state, result in (("completed", "blocked_destination"), ("completed", "unreachable"),
                              ("completed", "reachable"), ("running", None), ("interrupted", None)):
            doc = record(actions)
            doc["latest_inspection"].update(state=state, result=result)
            self.assertEqual(from_inspection_record("maison_demo", doc).connect_adapters, (), (state, result))

    def test_lookup_is_tenant_scoped_and_pending_is_unverified(self):
        store = {("maison_demo", "web_abc123"): record([])}
        websites = InspectionWebsites(lambda tenant, wid: store.get((tenant, wid)))
        self.assertIsNotNone(websites.get("maison_demo", "web_abc123"))
        self.assertIsNone(websites.get("other_demo", "web_abc123"))
        self.assertIsNone(websites.get("maison_demo", "../web"))
        self.assertIsNone(NoWebsites().get("maison_demo", "web_x"))

    def test_discovery_proposal_needs_a_connect_account_action(self):
        h = LabHarness()
        self.addCleanup(h.close)
        service = h.app.state.connections
        store = {("maison_demo", "web_ready"): {**record([{"action": "connect_account", "adapter_id": "http",
                                                           "message": "m"}]), "id": "web_ready"},
                 ("maison_demo", "web_hint"): {**record([{"action": "supply_descriptor", "message": "m"}]),
                                               "id": "web_hint"}}
        service.websites = InspectionWebsites(lambda tenant, wid: store.get((tenant, wid)))
        operator = DEMO_PRINCIPALS["demo-operator-key"]
        body = dict(environment="fixture", provider="p", base_url="http://127.0.0.1:1", test_resources=RESOURCES,
                    source="discovery_proposal")
        conn = service.create(operator, ConnectionCreate(website_id="web_ready", **body))
        self.assertEqual(conn["website"]["connect_adapters"], ["http"])
        with self.assertRaises(HTTPException) as caught:
            service.create(operator, ConnectionCreate(website_id="web_hint", **body))
        self.assertEqual(caught.exception.detail["code"], "website_not_offering_adapter")
        with self.assertRaises(HTTPException) as caught:
            service.create(operator, ConnectionCreate(website_id="web_missing", **body))
        self.assertEqual(caught.exception.status_code, 404)


class WebsiteStoreTest(unittest.TestCase):
    """Connections resolve websites through bot 11's tenant-scoped store, as wired in gateway/app.py."""

    def setUp(self):
        self.h = LabHarness()
        self.addCleanup(self.h.close)

    def body(self, website_id, **extra):
        return {"website_id": website_id, "environment": "fixture", "provider": "p",
                "base_url": "http://127.0.0.1:8199", "test_resources": RESOURCES, **extra}

    def test_app_wires_the_website_store(self):
        self.assertIsInstance(self.h.app.state.connections.websites, InspectionWebsites)
        self.assertEqual(self.h.website["latest_inspection"]["result"], "integration_candidate")

    def test_missing_website_is_rejected(self):
        for source in ("operator_declared", "discovery_proposal"):
            r = self.h.post("/v1/connections", self.body("web_doesnotexist", source=source))
            self.assertEqual(r.status_code, 404, r.text)
            self.assertEqual(r.json()["error"]["code"] if "error" in r.json() else r.json()["detail"]["code"],
                             "website_not_found")

    def test_cross_tenant_website_is_rejected(self):
        other = Principal("other_demo", "operator_other", "operator", None, frozenset(),
                          DEMO_PRINCIPALS["demo-operator-key"].permissions)
        _, theirs = self.h.app.state.websites.register(other, self.h.site.origin + "/storefront",
                                                         self.h.site.origin + "/openapi.json")
        self.h.app.state.websites.wait_idle()
        self.assertEqual(self.h.app.state.websites.lookup("other_demo", theirs["id"])["latest_inspection"]["result"],
                         "integration_candidate")
        self.assertIsNone(self.h.app.state.websites.lookup("maison_demo", theirs["id"]))
        for source in ("operator_declared", "discovery_proposal"):
            r = self.h.post("/v1/connections", self.body(theirs["id"], source=source))
            self.assertEqual(r.status_code, 404, r.text)
        self.assertEqual(self.h.client.get("/v1/connections", headers=OPERATOR).json().get("connections", []), [])

    def test_discovery_proposal_needs_the_inspection_to_offer_the_adapter(self):
        r = self.h.post("/v1/connections", self.body(self.h.website_id, source="discovery_proposal"))
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(r.json()["website"]["connect_adapters"], ["http"])
        self.assertTrue(r.json()["website"]["verified"])
        hints = self.h.register("/storefront/")
        self.assertEqual(hints["latest_inspection"]["result"], "reachable")
        self.assertNotIn("connect_account", [a["action"] for a in hints["latest_inspection"]["next_actions"]])
        r = self.h.post("/v1/connections", self.body(hints["id"], source="discovery_proposal"))
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn("website_not_offering_adapter", r.text)


if __name__ == "__main__":
    unittest.main()
