"""mapped_http: a store described by a reviewed mapping, read-only, with untrusted provider output."""
import json
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest import TestCase, main
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

from gateway.commerce import (CommerceContext, ConnectorConfigError, ConnectorRegistry, InvalidEvidence,
                              MappedHttpConnector, ProductQuery, VerificationUnavailable)
from gateway.commerce.mapping import load_mapping
from gateway.company import CompanyProfile, ConnectorConfig

CTX = CommerceContext("maison_demo", "cus_alice")
CATALOG = {"ok": True, "data": [
    {"id": 1, "name": "Cloud Cream", "category": "Moisturizer", "tags": ["hydration", "comfort"],
     "price": "34.00", "stock": 3},
    {"id": 2, "name": "Lip Veil", "category": "Lip care", "tags": ["gloss"], "price": "24.5", "stock": 0},
    {"id": 3, "name": "Night Serum", "category": "Serum", "tags": ["repair"], "price": 58, "stock": 9},
]}
ORDERS = {"A1": {"order": {"number": "A1", "buyer": {"id": "cus_alice"}, "state": "delivered", "total": "68.00",
                           "deliveredAt": "2026-11-01T00:00:00+00:00", "tracking": "TRK1"}},
          "B1": {"order": {"number": "B1", "buyer": {"id": "cus_bob"}, "state": "delivered", "total": "10.00"}}}


def mapping(**changes):
    base = {
        "version": 1, "base_url": "https://store.example", "auth": {"scheme": "none"},
        "products": {"path": "/api/catalog", "items": "data", "params": {"q": "{query}"},
                     "fields": {"id": {"path": "id", "transform": "string"}, "name": "name",
                                "description": {"join": ["category", "tags"]},
                                "price_cents": {"path": "price", "transform": "dollars_to_cents"},
                                "inventory": "stock"}},
        "order": {"path": "/api/orders/{order_id}", "items": "order",
                  "fields": {"id": "number", "customer_id": "buyer.id", "status": "state",
                             "total_cents": {"path": "total", "transform": "dollars_to_cents"},
                             "delivered_at": "deliveredAt", "tracking_number": "tracking"}},
    }
    base.update(changes)
    return base


class Store:
    def __init__(self, status=200, body=None):
        self.requests, self.status, self.body = [], status, body

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.body is not None:
            return httpx.Response(self.status, content=self.body)
        if request.url.path == "/api/catalog":
            return httpx.Response(self.status, json=CATALOG)
        order = ORDERS.get(request.url.path.rsplit("/", 1)[-1])
        return httpx.Response(200, json=order) if order else httpx.Response(404, json={"error": "not found"})


def connector(store=None, credential=None, roles=("read",), **changes):
    spec = ConnectorConfig(id="store", kind="mapped_http", provider="Example store", roles=roles,
                           credential_ref="STORE_KEY" if credential else None, mapping=mapping(**changes))
    return MappedHttpConnector(spec, credential, transport=httpx.MockTransport(store or Store()))


class MappingValidationTests(TestCase):
    def rejects(self, **changes):
        with self.assertRaises(ConnectorConfigError):
            load_mapping(mapping(**changes))

    def test_unsafe_or_incomplete_mappings_are_refused(self):
        self.rejects(base_url="http://store.example")
        self.rejects(base_url="https://user:pw@store.example")
        self.rejects(auth={"scheme": "header"})
        self.rejects(auth={"scheme": "header", "header": "Cookie"})
        products = mapping()["products"]
        self.rejects(products={**products, "params": {"api_key": "abc"}})
        self.rejects(products={**products, "path": "/api/{tenant_id}/catalog"})
        self.rejects(products={**products, "path": "https://elsewhere.example/catalog"})
        self.rejects(products={**products, "fields": {"id": "id", "name": "name"}})
        self.rejects(products={**products, "fields": {**products["fields"], "secret": "x"}})
        self.rejects(order={**mapping()["order"], "path": "/api/orders"})
        self.rejects(products=None, order=None)

    def test_a_mapping_never_writes(self):
        with self.assertRaises(ConnectorConfigError):
            connector(roles=("read", "write", "verify"))

    def test_credentialed_auth_needs_a_credential(self):
        with self.assertRaises(ConnectorConfigError):
            connector(auth={"scheme": "bearer"})


class MappedReadTests(TestCase):
    def test_products_are_mapped_filtered_and_typed(self):
        store = Store()
        found = connector(store).search_products(CTX, ProductQuery(query="hydration", max_price_cents=None))
        self.assertEqual([(p.id, p.price_cents, p.inventory) for p in found], [("1", 3400, 3)])
        self.assertEqual(found[0].description, "Moisturizer, hydration, comfort")
        self.assertEqual(found[0].currency, "USD")
        self.assertEqual(store.requests[0].url.params["q"], "hydration")
        cheap = connector().search_products(CTX, ProductQuery(query="", max_price_cents=3000))
        self.assertEqual([p.name for p in cheap], ["Lip Veil"])
        self.assertEqual(cheap[0].price_cents, 2450)

    def test_provider_filtering_is_trusted_but_price_is_always_enforced(self):
        products = {**mapping()["products"], "filter": "provider"}
        found = connector(products=products).search_products(CTX, ProductQuery(query="nothing", max_price_cents=4000))
        self.assertEqual(sorted(p.id for p in found), ["1", "2"])

    def test_auth_headers_come_only_from_the_credential(self):
        store = Store()
        connector(store, "s3cret", auth={"scheme": "bearer"}).search_products(CTX, ProductQuery())
        self.assertEqual(store.requests[0].headers["authorization"], "Bearer s3cret")
        store = Store()
        connector(store, "k", auth={"scheme": "header", "header": "X-Api-Key"}).search_products(CTX, ProductQuery())
        self.assertEqual(store.requests[0].headers["x-api-key"], "k")
        self.assertNotIn("authorization", store.requests[0].headers)
        store = Store()
        connector(store).search_products(CTX, ProductQuery())
        self.assertNotIn("authorization", store.requests[0].headers)

    def test_provider_failures_are_unavailable_or_invalid_never_empty(self):
        refused = Store(status=401, body=b"{}")
        with self.assertRaises(VerificationUnavailable) as caught:
            connector(refused).search_products(CTX, ProductQuery())
        self.assertEqual(caught.exception.code, "authorization_required")
        with self.assertRaises(InvalidEvidence):
            connector(Store(body=b"<html>")).search_products(CTX, ProductQuery())
        with self.assertRaises(InvalidEvidence):
            connector(Store(body=json.dumps({"data": [{"id": "x", "name": "n"}]}).encode())).search_products(
                CTX, ProductQuery())
        with self.assertRaises(InvalidEvidence):
            connector(Store(body=b'{"data": 1}')).search_products(CTX, ProductQuery())
        with self.assertRaises(InvalidEvidence):
            connector(Store(body=b'{"other": []}')).search_products(CTX, ProductQuery())
        huge = json.dumps({"data": [], "pad": "x" * (2 * 1024 * 1024)}).encode()
        with self.assertRaises(InvalidEvidence):
            connector(Store(body=huge)).search_products(CTX, ProductQuery())
        with self.assertRaises(VerificationUnavailable) as caught:
            connector(Store(status=500, body=huge)).search_products(CTX, ProductQuery())
        self.assertEqual(caught.exception.code, "verification_unavailable")

    def test_compressed_error_bodies_keep_their_access_code(self):
        import gzip
        body = gzip.compress(b'{"code": "token_expired"}')
        transport = httpx.MockTransport(lambda request: httpx.Response(
            401, content=body, headers={"content-encoding": "gzip"}))
        spec = ConnectorConfig(id="store", kind="mapped_http", provider="Store", roles=("read",), mapping=mapping())
        with self.assertRaises(VerificationUnavailable) as caught:
            MappedHttpConnector(spec, None, transport=transport).search_products(CTX, ProductQuery())
        self.assertEqual(caught.exception.code, "reauthorization_required")

    def test_bodies_are_read_no_further_than_the_limit(self):
        def endless():
            yield b'{"data": ['
            for _ in range(10_000):
                yield b"x" * 1024
        transport = httpx.MockTransport(lambda request: httpx.Response(200, content=endless()))
        spec = ConnectorConfig(id="store", kind="mapped_http", provider="Store", roles=("read",), mapping=mapping())
        reader = MappedHttpConnector(spec, None, transport=transport)
        with self.assertRaises(InvalidEvidence):
            reader.search_products(CTX, ProductQuery())

    def test_cent_strings_are_parsed_as_integers(self):
        products = {**mapping()["products"], "fields": {"id": {"path": "id", "transform": "string"}, "name": "name",
                                                       "price_cents": {"path": "cents", "transform": "integer"}}}
        body = json.dumps({"data": [{"id": 1, "name": "A", "cents": "3400"}]}).encode()
        found = connector(Store(body=body), products=products).search_products(CTX, ProductQuery())
        self.assertEqual(found[0].price_cents, 3400)
        bad = json.dumps({"data": [{"id": 1, "name": "A", "cents": "34.5"}]}).encode()
        with self.assertRaises(InvalidEvidence):
            connector(Store(body=bad), products=products).search_products(CTX, ProductQuery())

    def test_orders_are_visible_only_to_their_customer(self):
        store = Store()
        reader = connector(store)
        order = reader.get_order(CTX, "A1")
        self.assertEqual((order.id, order.customer_id, order.total_cents, order.tracking_number, order.carrier),
                         ("A1", "cus_alice", 6800, "TRK1", ""))
        self.assertIsNone(reader.get_order(CTX, "B1"))
        self.assertIsNone(reader.order_evidence(CTX, "B1"))
        self.assertIsNone(reader.get_order(CTX, "missing"))
        evidence = reader.order_evidence(CTX, "A1")
        self.assertEqual((evidence.customer_id, evidence.return_exists), ("cus_alice", False))
        reader.get_order(CTX, "a/../b")
        self.assertEqual(store.requests[-1].url.raw_path, b"/api/orders/a%2F..%2Fb")


class FingerprintTests(TestCase):
    def test_connectors_without_a_mapping_keep_their_pinned_fingerprints(self):
        from gateway.commerce.registry import fingerprint
        spec = ConnectorConfig(id="company_api", kind="http", provider="Acme", roles=("read", "verify"),
                               settings={"base_url": "https://api.acme.example", "timeout_ms": 5000},
                               credential_ref="ACME_KEY")
        # The value main computed before ConnectorConfig.mapping existed.
        self.assertEqual(fingerprint(spec), "3d19eeacd813c3a0f83bc777704206f1")
        mapped = ConnectorConfig(id="store", kind="mapped_http", provider="Store", roles=("read",), mapping=mapping())
        changed = ConnectorConfig(id="store", kind="mapped_http", provider="Store", roles=("read",),
                                  mapping=mapping(base_url="https://other.example"))
        self.assertNotEqual(fingerprint(mapped), fingerprint(changed))


class MappedBindingTests(TestCase):
    def profile(self, capabilities, **changes):
        return CompanyProfile.model_validate({
            "tenant_id": "maison_demo", "display_name": "Store", "environment": "sandbox",
            "capabilities": capabilities,
            "connectors": [{"id": "store", "kind": "mapped_http", "provider": "Store", "roles": ["read"],
                            "mapping": mapping(**changes)}],
            "bindings": {"read": "store"}})

    def factories(self):
        return {"mapped_http": lambda spec, credential: MappedHttpConnector(
            spec, credential, transport=httpx.MockTransport(Store()))}

    def test_a_public_mapping_needs_no_credential(self):
        profile = self.profile(["products.search", "orders.track"])
        self.assertEqual(profile.available_capabilities({}), {"products.search", "orders.track"})
        tenant = ConnectorRegistry.from_profile(profile, self.factories(), credentials={}.get).tenant("maison_demo")
        self.assertTrue(tenant.available("orders.track"))

    def test_a_credentialed_mapping_without_its_credential_is_unbound(self):
        profile = self.profile(["products.search"], auth={"scheme": "bearer"})
        self.assertEqual(profile.available_capabilities({}), frozenset())
        tenant = ConnectorRegistry.from_profile(profile, self.factories(), credentials={}.get).tenant("maison_demo")
        self.assertEqual(tenant.status["store"], "missing_credentials")
        self.assertFalse(tenant.available("products.search"))

    def test_a_capability_the_mapping_does_not_describe_cannot_be_bound(self):
        with self.assertRaises(ConnectorConfigError):
            ConnectorRegistry.from_profile(self.profile(["orders.track"], order=None), self.factories())

    def test_the_gateway_serves_a_mapped_store_end_to_end(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.json"
            path.write_text(self.profile(["products.search", "orders.track"]).model_dump_json())
            store = Store()
            factory = lambda spec, credential: MappedHttpConnector(spec, credential, transport=httpx.MockTransport(store))
            from gateway.app import create_app
            from gateway.config import Settings
            with patch("gateway.app.mapped_http_factory", factory), \
                    TestClient(create_app(settings=Settings(db_path=str(Path(tmp) / "g.db"),
                                                            company_config=str(path)))) as client:
                agent = {"Authorization": "Bearer demo-agent-key"}

                def submit(capability, data):
                    return client.post("/v1/intents", headers={**agent, "Idempotency-Key": str(uuid4())},
                                       json={"capability": capability, "input": data})
                found = submit("products.search", {"query": "serum"}).json()
                self.assertEqual(found["status"], "succeeded")
                self.assertEqual([p["name"] for p in found["result"]["products"]], ["Night Serum"])
                tracked = submit("orders.track", {"order_id": "A1"}).json()
                self.assertEqual((tracked["status"], tracked["result"]["order"]["id"]), ("succeeded", "A1"))
                other = submit("orders.track", {"order_id": "B1"}).json()
                self.assertEqual(other["status"], "denied")
                self.assertNotIn("B1", json.dumps(other.get("result")))
                returns = submit("returns.create", {"order_id": "A1", "reason": "Wrong item"})
                self.assertEqual(returns.status_code, 403, returns.text)


if __name__ == "__main__":
    main()
