"""Mapping proposals: drafted from a sample or an OpenAPI document, previewed, never bound."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.commerce.mapping import load_mapping
from gateway.websites.mapping_proposal import ProposalError, propose_from_openapi, propose_from_sample

OPERATOR = {"Authorization": "Bearer demo-operator-key"}
AGENT = {"Authorization": "Bearer demo-agent-key"}
SAMPLE = {"ok": True, "data": [
    {"id": "dew-cream", "name": "Cloud Cream", "category": "Moisturizer", "tags": ["hydration"], "priceCents": 3400},
    {"id": "dew-veil", "name": "Lip Veil", "category": "Lip care", "tags": ["gloss"], "priceCents": 2400}]}
SHOP = [{"product_id": 7, "title": "Chair", "body_html": "Oak", "price": "120.50", "currency_code": "USD",
         "inventory_quantity": 4}]
SPEC = {
    "openapi": "3.0.3", "info": {"title": "Acme Shop", "version": "1"},
    "servers": [{"url": "https://api.acme.example/v2"}],
    "paths": {
        "/products": {"get": {"parameters": [{"name": "search", "in": "query"}], "responses": {"200": {
            "content": {"application/json": {"schema": {"type": "object", "properties": {
                "items": {"type": "array", "items": {"$ref": "#/components/schemas/Product"}}}}}}}}}},
        "/customers/{customerId}/orders/{orderId}": {"get": {"responses": {"200": {"content": {
            "application/json": {"schema": {"$ref": "#/components/schemas/Order"}}}}}}},
        "/admin/products": {"get": {"responses": {"200": {"description": "internal"}}}},
    },
    "components": {"schemas": {
        "Product": {"type": "object", "properties": {"sku": {"type": "string"}, "title": {"type": "string"},
                                                     "price": {"type": "number"}, "stock": {"type": "integer"}}},
        "Order": {"type": "object", "properties": {"orderNumber": {"type": "string"},
                                                   "customerId": {"type": "string"}, "status": {"type": "string"},
                                                   "total": {"type": "number"},
                                                   "trackingNumber": {"type": "string"}}}}},
}


class SampleProposalTests(TestCase):
    def test_a_wrapped_catalog_becomes_a_reviewable_read_only_mapping(self):
        proposal = propose_from_sample(SAMPLE, url="https://ambassadors-mvp.vercel.app/api/v1/catalog",
                                       provider="Dew Edit", tenant_id="maison_demo")
        self.assertEqual(proposal["status"], "ready_for_review")
        mapping = proposal["mapping"]
        self.assertEqual((mapping["base_url"], mapping["auth"]), ("https://ambassadors-mvp.vercel.app", {"scheme": "none"}))
        self.assertEqual(mapping["products"]["fields"]["price_cents"], "priceCents")
        self.assertEqual(mapping["products"]["filter"], "gateway")
        self.assertEqual(proposal["profile"]["connectors"][0]["roles"], ["read"])
        self.assertEqual(proposal["profile"]["capabilities"], ["products.search"])
        self.assertEqual(proposal["preview"]["products"][0]["description"], "Moisturizer, hydration")
        load_mapping(mapping)

    def test_decimal_prices_numeric_ids_and_search_parameters_are_recognised(self):
        proposal = propose_from_sample(SHOP, url="https://shop.example/api/products?q=chair", provider="Shop")
        fields = proposal["mapping"]["products"]["fields"]
        self.assertEqual(fields["id"], {"path": "product_id", "transform": "string"})
        self.assertEqual(fields["price_cents"], {"path": "price", "transform": "dollars_to_cents"})
        self.assertEqual(proposal["mapping"]["products"]["params"], {"q": "{query}"})
        self.assertEqual(proposal["mapping"]["products"]["filter"], "provider")
        self.assertNotIn("items", proposal["mapping"]["products"])
        self.assertEqual(proposal["preview"]["products"][0],
                         {"id": "7", "name": "Chair", "description": "Oak", "price_cents": 12050,
                          "currency": "USD", "inventory": 4})

    def test_a_response_without_records_is_refused(self):
        for empty in ({"ok": True}, [], {"data": []}, [1, 2]):
            with self.assertRaises(ProposalError):
                propose_from_sample(empty, url="https://shop.example/api", provider="Shop")

    def test_fixed_query_parameters_are_kept_and_secrets_dropped(self):
        proposal = propose_from_sample(SHOP, url="https://shop.example/api/products?collection=summer&q=x&api_key=k",
                                       provider="Shop")
        self.assertEqual(proposal["mapping"]["products"]["params"], {"collection": "summer", "q": "{query}"})
        self.assertTrue(any("api_key" in note for note in proposal["notes"]))

    def test_cent_fields_given_as_strings_are_not_multiplied(self):
        rows = [{"id": "a", "name": "A", "priceCents": "3400"}]
        proposal = propose_from_sample(rows, url="https://shop.example/api/products", provider="Shop")
        self.assertEqual(proposal["mapping"]["products"]["fields"]["price_cents"],
                         {"path": "priceCents", "transform": "integer"})
        self.assertEqual(proposal["preview"]["products"][0]["price_cents"], 3400)


class OpenApiProposalTests(TestCase):
    def test_product_search_and_order_lookup_are_mapped_from_the_spec(self):
        proposal = propose_from_openapi(SPEC)
        self.assertEqual(proposal["status"], "ready_for_review", proposal["problems"])
        mapping = proposal["mapping"]
        self.assertEqual(mapping["base_url"], "https://api.acme.example/v2")
        self.assertEqual(mapping["auth"], {"scheme": "bearer"})
        self.assertEqual(mapping["products"]["path"], "/products")
        self.assertEqual(mapping["products"]["items"], "items")
        self.assertEqual(mapping["products"]["params"], {"search": "{query}"})
        self.assertEqual(mapping["order"]["path"], "/customers/{customer_id}/orders/{order_id}")
        self.assertEqual(mapping["order"]["fields"]["customer_id"], "customerId")
        self.assertEqual(sorted(proposal["profile"]["capabilities"]), ["orders.track", "products.search"])
        self.assertTrue(any("credential_ref" in note for note in proposal["notes"]))

    def test_a_spec_without_a_server_needs_a_base_url(self):
        spec = {**SPEC, "servers": []}
        with self.assertRaises(ProposalError):
            propose_from_openapi(spec)
        self.assertEqual(propose_from_openapi(spec, base_url="https://api.acme.example")["mapping"]["base_url"],
                         "https://api.acme.example")


class ProposalRouteTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.client = TestClient(create_app(db_path=str(Path(temp.name) / "p.db")))
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def post(self, body, headers=OPERATOR):
        return self.client.post("/v1/integrations/mapping-proposals", headers=headers, json=body)

    def test_operators_get_a_proposal_for_their_tenant(self):
        response = self.post({"kind": "sample", "provider": "Dew Edit", "url": "https://store.example/api/catalog",
                              "document": SAMPLE})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["profile"]["tenant_id"], "maison_demo")
        self.assertEqual(self.post({"kind": "openapi", "provider": "Acme", "document": SPEC}).status_code, 200)

    def test_fetches_go_through_the_egress_policy(self):
        with patch("gateway.app.fetch_json", return_value=SAMPLE) as fetch:
            response = self.post({"kind": "sample", "provider": "Dew Edit", "url": "https://store.example/api/catalog"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(fetch.call_args.args[0], "https://store.example/api/catalog")
        self.assertEqual(fetch.call_args.args[1].name, self.client.app.state.websites.policy.name)
        blocked = self.post({"kind": "sample", "provider": "x", "url": "http://127.0.0.1:9/catalog"})
        self.assertEqual(blocked.status_code, 422, blocked.text)

    def test_agents_cannot_propose_and_bad_input_is_a_validation_error(self):
        self.assertEqual(self.post({"kind": "sample", "provider": "x", "url": "https://s.example", "document": SAMPLE},
                                   headers=AGENT).status_code, 403)
        self.assertEqual(self.post({"kind": "sample", "provider": "x"}).json()["detail"]["code"], "document_required")
        self.assertEqual(self.post({"kind": "sample", "provider": "x", "document": SAMPLE}).json()["detail"]["code"],
                         "url_required")
        self.assertEqual(self.post({"kind": "openapi", "provider": "x", "document": {"nope": 1}}).status_code, 422)
        self.assertEqual(self.post({"kind": "sample", "provider": "x", "url": "https://s.example/c",
                                    "document": []}).json()["detail"]["code"], "no_record_list")


if __name__ == "__main__":
    main()
