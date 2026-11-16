"""In-process lab harness: gateway app + the lab fixture provider behind an httpx transport.

The provider keeps its own database; effects are counted only through its admin ledger.
"""
import json
from pathlib import Path
import tempfile

import httpx
from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.config import Settings
from gateway.connlab.fixture_provider import create_lab_provider_app
from gateway.websites.fixture_site import FixtureWebsite

OPERATOR = {"Authorization": "Bearer demo-operator-key"}
VIEWER = {"Authorization": "Bearer demo-viewer-key"}
REVIEWER = {"Authorization": "Bearer demo-reviewer-key"}
AGENT = {"Authorization": "Bearer demo-agent-key"}
TOKENS = {"oms": "tok-maison-lab", "readonly": "tok-readonly-lab", "other": "tok-other-account-lab",
          "wrong": "tok-not-issued-lab", "products": "tok-products-lab"}
BASE_URL = "http://127.0.0.1:8199"
RESOURCES = {"customer_id": "cus_alice", "order_id": "ord_1001", "denied_customer_id": "cus_bob"}


class SharedTransport(httpx.BaseTransport):
    """Routes the gateway's httpx requests into the provider TestClient.

    Starlette's TestClient is built on ``httpx2`` when that package is installed (the ``mcp`` extra pulls it in),
    so its transport cannot be handed to the gateway's ``httpx`` clients directly.
    """

    def __init__(self, provider: TestClient):
        self.provider = provider

    def handle_request(self, request):
        r = self.provider.request(request.method, str(request.url), headers=dict(request.headers),
                                  content=request.read())
        return httpx.Response(r.status_code, headers=list(r.headers.multi_items()), content=r.content,
                              request=request)

    def close(self):
        pass


class LabHarness:
    def __init__(self, **settings):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        secrets = root / "secrets.json"
        secrets.write_text(json.dumps({"maison_demo": {"fixture-oms": TOKENS["oms"], "fixture-readonly": TOKENS["readonly"],
                                                       "fixture-other-account": TOKENS["other"],
                                                       "fixture-revoked": TOKENS["wrong"],
                                                       "fixture-products": TOKENS["products"]},
                                       "other_demo": {"other-oms": "tok-other-tenant-lab"}}))
        self.provider = TestClient(create_lab_provider_app(
            str(root / "provider.db"), {"maison_demo": TOKENS["oms"]}, "lab-admin",
            alias_tokens={TOKENS["readonly"]: "maison_demo", TOKENS["other"]: "maison_demo",
                          TOKENS["products"]: "maison_demo"},
            token_scopes={TOKENS["readonly"]: ("orders:read", "products:read"), TOKENS["products"]: ("products:read",)},
            token_accounts={TOKENS["other"]: "acct_someone_else"}))
        self.site = FixtureWebsite(api_base_url=BASE_URL).start()
        self.app = create_app(settings=Settings(db_path=str(root / "gateway.db"), log_access=False,
                                                connection_fixture_secrets=str(secrets),
                                                website_egress="slice_a_fixture",
                                                website_fixture_origins=(self.site.origin,), **settings))
        factory = lambda: SharedTransport(self.provider)  # noqa: E731
        self.app.state.connections.transport_factory = factory
        self.app.state.registry.transport_factory = factory
        self.client = TestClient(self.app).__enter__()
        self.secret_values = list(TOKENS.values()) + ["tok-other-tenant-lab"]
        self.website = self.register("/storefront", "/openapi.json")
        self.website_id = self.website["id"]

    def close(self):
        self.client.__exit__(None, None, None)
        self.provider.close()
        self.site.stop()
        self.tmp.cleanup()

    def register(self, path, descriptor_path=None, headers=OPERATOR) -> dict:
        body = {"url": self.site.origin + path}
        if descriptor_path:
            body["descriptor"] = {"kind": "openapi", "url": self.site.origin + descriptor_path}
        r = self.client.post("/v1/websites", headers=headers, json=body)
        assert r.status_code in (200, 202), r.text
        self.app.state.websites.wait_idle()
        return self.client.get(f"/v1/websites/{r.json()['id']}", headers=headers).json()

    def provider_returns(self) -> list[dict]:
        response = self.provider.get("/_admin/returns", headers={"Authorization": "Bearer lab-admin"})
        response.raise_for_status()
        return response.json()

    def fault(self, **fault):
        self.provider.post("/_admin/faults", headers={"Authorization": "Bearer lab-admin"}, json=fault).raise_for_status()

    def create(self, **overrides) -> dict:
        body = {"website_id": self.website_id, "environment": "fixture", "provider": "Lab fixture OMS",
                "base_url": BASE_URL, "test_resources": RESOURCES, **overrides}
        response = self.client.post("/v1/connections", headers=OPERATOR, json=body)
        assert response.status_code == 201, response.text
        return response.json()

    def post(self, path, body, headers=OPERATOR, **kw):
        return self.client.post(path, headers=headers, json=body, **kw)

    def authorize(self, conn, ref="fixture-oms") -> dict:
        r = self.post(f"/v1/connections/{conn['id']}/authorization", {"secret_ref": ref,
                                                                       "expected_revision": conn["revision"]})
        assert r.status_code == 200, r.text
        return r.json()

    def check(self, conn) -> dict:
        r = self.post(f"/v1/connections/{conn['id']}/checks", {"expected_revision": conn["revision"]})
        assert r.status_code == 200, r.text
        return r.json()

    def declare_writes(self, conn) -> dict:
        r = self.client.patch(f"/v1/connections/{conn['id']}", headers=OPERATOR,
                              json={"expected_revision": conn["revision"], "idempotent_writes": True,
                                    "lookup_by_operation": True})
        assert r.status_code == 200, r.text
        return r.json()

    def publish(self, conn, capability, action="publish"):
        return self.post(f"/v1/connections/{conn['id']}/capability-bindings",
                         {"capability": capability, "action": action, "expected_revision": conn["revision"]})

    def lab(self, key, **body):
        return self.client.post("/v1/lab/runs", headers={**OPERATOR, "Idempotency-Key": key}, json=body)

    def ready_connection(self, capabilities=("orders.track", "returns.create")) -> dict:
        conn = self.authorize(self.create())
        conn = self.declare_writes(conn)
        conn = self.check(conn)["connection"]
        for capability in capabilities:
            r = self.publish(conn, capability)
            assert r.status_code == 200, r.text
            conn = r.json()
        return conn


def readiness(conn) -> dict[str, dict]:
    return {r["capability"]: r for r in conn["readiness"]}
