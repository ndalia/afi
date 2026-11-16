"""The spec analyzer proposes a mapping, reports gaps and never proposes a write."""
import json
from pathlib import Path
from unittest import TestCase

from gateway.commerce.fake_provider import create_provider_app
from gateway.company import CompanyProfile
from gateway.websites.openapi import SpecError, propose

EXAMPLES = Path(__file__).resolve().parents[2] / "examples" / "openapi"


def statuses(proposal):
    return {m.requirement: m.status for m in proposal.matches}


class FakeProviderSpecTests(TestCase):
    def test_the_fake_providers_own_spec_maps_every_route(self):
        spec = create_provider_app(":memory:", {"maison_demo": "t"}, "a").openapi()
        spec["servers"] = [{"url": "http://127.0.0.1:9999"}]
        proposal = propose(spec)
        self.assertEqual(set(statuses(proposal).values()), {"ready"})
        self.assertEqual(proposal.base_url, "http://127.0.0.1:9999")
        self.assertEqual(sorted(proposal.ignored), ["DELETE /_admin/faults", "GET /_admin/returns",
                                                    "POST /_admin/faults"])
        self.assertEqual(proposal.missing, [])

    def test_the_committed_example_matches_the_running_provider(self):
        live = create_provider_app(":memory:", {"maison_demo": "t"}, "a").openapi()
        committed = json.loads((EXAMPLES / "fake-provider.json").read_text())
        self.assertEqual(committed["paths"], live["paths"])

    def test_writes_are_never_proposed_even_when_the_spec_suggests_they_are_safe(self):
        proposal = propose((EXAMPLES / "fake-provider.json").read_text())
        profile = CompanyProfile.model_validate(proposal.profile)
        self.assertNotIn("returns.create", profile.capabilities)
        self.assertEqual(set(profile.capabilities), {"products.search", "orders.track"})
        connector = profile.connectors[0]
        self.assertEqual((connector.kind, connector.roles), ("http", ("read", "verify")))
        self.assertIs(connector.settings["idempotent_writes"], False)
        self.assertIs(connector.settings["lookup_by_operation"], False)
        self.assertIsNone(profile.bindings.write)
        self.assertEqual(proposal.write["status"], "not_enabled")
        suggested = {g["setting"]: (g["spec_suggests"], g["proposed"]) for g in proposal.guarantees}
        self.assertEqual(suggested, {"idempotent_writes": (True, False), "lookup_by_operation": (True, False),
                                     "absence_authoritative_after_seconds": (False, None)})


class OtherCompanySpecTests(TestCase):
    def setUp(self):
        self.proposal = propose((EXAMPLES / "acme-outfitters.json").read_text(), tenant_id="acme")

    def test_a_differently_shaped_api_needs_adapters_and_reports_what_is_missing(self):
        self.assertEqual(statuses(self.proposal), {
            "order_lookup": "needs_adapter", "return_create": "needs_adapter", "return_lookup": "partial",
            "order_evidence": "missing", "product_search": "needs_adapter"})
        by_id = {m.requirement: m for m in self.proposal.matches}
        self.assertEqual(by_id["order_lookup"].endpoint, "GET /orders/{orderNumber}")
        self.assertIn("not by the gateway's operation key", by_id["return_lookup"].notes[-1])
        self.assertIn("No Idempotency-Key header", by_id["return_create"].notes[0])
        self.assertIn("Order eligibility evidence: no endpoint found", self.proposal.missing)

    def test_nothing_is_served_until_an_adapter_exists(self):
        profile = CompanyProfile.model_validate(self.proposal.profile)
        self.assertEqual(profile.capabilities, ())
        self.assertEqual(profile.connectors[0].roles, ("read",))
        self.assertIsNone(profile.connectors[0].credential_ref)
        self.assertEqual(self.proposal.base_url, "https://api.acme-outfitters.example/v2")


class InputTests(TestCase):
    def test_rejects_documents_that_are_not_openapi_3(self):
        for text in ("not json", json.dumps({"swagger": "2.0", "paths": {"/a": {}}}), json.dumps({"openapi": "3.1.0"})):
            with self.subTest(text=text), self.assertRaises(SpecError):
                propose(text)

    def test_untrusted_refs_outside_the_document_are_not_followed(self):
        spec = {"openapi": "3.1.0", "info": {"title": "Remote refs"}, "paths": {
            "/v1/returns/{key}": {"get": {"parameters": [{"$ref": "https://evil.example/param.json"}]}}}}
        match = {m.requirement: m for m in propose(spec).matches}["return_lookup"]
        self.assertEqual(match.status, "partial")


class DescriptorBoundsTests(TestCase):
    def spec(self, **extra):
        return {"openapi": "3.0.3", "info": {"title": "T"}, "paths": {"/v1/products": {"get": {}}}, **extra}

    def test_deep_or_huge_documents_are_rejected_before_analysis(self):
        deep = "[" * 5000 + "]" * 5000
        nested = {"openapi": "3.0.3", "paths": {"/x": {"get": {}}}, "x": {}}
        cursor = nested["x"]
        for _ in range(80):
            cursor["a"] = {}
            cursor = cursor["a"]
        for document in (deep,
                         json.dumps(nested), json.dumps(self.spec(x=list(range(250_000)))), b"\xff\xfe"):
            with self.subTest(size=len(document)):
                with self.assertRaises(SpecError):
                    propose(document)

    def test_too_many_operations_are_rejected(self):
        paths = {f"/v1/items{i}": {"get": {}} for i in range(2001)}
        with self.assertRaises(SpecError):
            propose(self.spec(paths=paths))

    def test_external_references_are_counted_and_never_followed(self):
        document = self.spec(paths={"/v1/products": {"get": {"parameters": [{"$ref": "https://attacker.example/p.json"}]}}})
        proposal = propose(document)
        self.assertEqual(proposal.external_refs_ignored, 1)
        self.assertIn("References: 1 external $ref value(s) were not followed", proposal.missing)
        self.assertEqual(proposal.write["status"], "not_enabled")


def _spec(paths, title="Store API"):
    return {"openapi": "3.0.3", "info": {"title": title, "version": "1"}, "paths": paths}


PRODUCTS = {"get": {"operationId": "searchProducts", "responses": {"200": {"description": "ok"}}}}


class ReviewedEdgeCaseTests(TestCase):
    def test_a_long_api_title_still_produces_a_valid_proposal(self):
        proposal = propose(_spec({"/v1/products": PRODUCTS}, title="A" * 120))
        self.assertEqual(proposal.title, "A" * 120)
        self.assertEqual(proposal.profile["connectors"][0]["provider"], "A" * 80)
        CompanyProfile.model_validate(proposal.profile)

    def test_internal_path_item_references_are_followed(self):
        spec = _spec({"/v1/products": {"$ref": "#/components/pathItems/Products"},
                      "/v1/returns": {"$ref": "https://evil.example/paths.json"}})
        spec["components"] = {"pathItems": {"Products": PRODUCTS}}
        proposal = propose(spec)
        self.assertEqual(statuses(proposal)["product_search"], "ready")
        self.assertEqual(statuses(proposal)["return_create"], "missing")
        self.assertEqual(proposal.external_refs_ignored, 1)

    def test_a_connector_shaped_route_outranks_a_better_scored_heuristic_match(self):
        with_query = {"get": {"operationId": "listProducts", "responses": {"200": {"description": "ok"}},
                              "parameters": [{"name": "q", "in": "query", "schema": {"type": "string"}}]}}
        proposal = propose(_spec({"/products": with_query, "/v1/products": PRODUCTS}))
        match = next(m for m in proposal.matches if m.requirement == "product_search")
        self.assertEqual((match.status, match.endpoint), ("ready", "GET /v1/products"))
