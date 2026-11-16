import unittest

from fastapi import HTTPException

from gateway.auth import DEMO_PRINCIPALS
from gateway.connections import InspectionWebsites
from gateway.connections.schemas import ConnectionCreate
from gateway.connections.websites import PendingWebsiteDirectory, from_inspection_record
from tests.connections.harness import RESOURCES, LabHarness


def record(actions):
    return {"schema_version": "website-inspection/v1", "id": "web_abc123", "submitted_url": "https://shop.example",
            "normalized_url": "https://shop.example/", "origin": "https://shop.example", "descriptor_url": None,
            "status": "integration_candidate", "created_at": "t", "created_by": "operator_demo", "inspected_at": "t",
            "latest_inspection": {"id": "insp_1", "next_actions": actions}, "inspections": []}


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

    def test_lookup_is_tenant_scoped_and_pending_is_unverified(self):
        store = {("maison_demo", "web_abc123"): record([])}
        websites = InspectionWebsites(lambda tenant, wid: store.get((tenant, wid)))
        self.assertIsNotNone(websites.get("maison_demo", "web_abc123"))
        self.assertIsNone(websites.get("other_demo", "web_abc123"))
        self.assertIsNone(websites.get("maison_demo", "../web"))
        self.assertFalse(PendingWebsiteDirectory().get("maison_demo", "web_x").verified)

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


if __name__ == "__main__":
    unittest.main()
