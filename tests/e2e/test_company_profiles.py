"""Independent checks of per-company profiles and GET /v1/workspace.

Startup is exercised the way uvicorn does it: a fresh interpreter loading
`gateway.app:app` with only environment configuration.
"""
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from fastapi.testclient import TestClient
from pydantic import ValidationError

from gateway.app import create_app
from gateway.commerce import ConnectorRegistry, ConnectorUnavailable, http_factory
from gateway.company import CompanyProfile
from gateway.config import Settings

ROOT = Path(__file__).resolve().parents[2]
AGENT = {"Authorization": "Bearer demo-agent-key"}
OTHER_AGENT = {"Authorization": "Bearer demo-other-agent-key"}
OPERATOR = {"Authorization": "Bearer demo-operator-key"}
SECRET_VALUE = "sk_test_do_not_leak_8c1f"
SECRET_URL = "https://user:pw@erp.sandbox.example.com/private/v1"
INTERNAL_URL = "https://erp.sandbox.example.com/private/v1"


def connector(**changes):
    base = {"id": "shop", "kind": "demo", "provider": "Local demo commerce", "roles": ["read", "write", "verify"]}
    return {**base, **changes}


def profile(tenant_id="maison_demo", environment="mock", capabilities=None, connectors=None, bindings=None,
            capability_bindings=None):
    doc = {
        "tenant_id": tenant_id, "display_name": "Maison Demo", "environment": environment, "currency": "USD",
        "capabilities": capabilities or ["products.search", "orders.track", "returns.create"],
        "connectors": connectors or [connector()],
        "bindings": bindings or {"read": "shop", "write": "shop", "verify": "shop"},
    }
    if capability_bindings is not None:
        doc["capability_bindings"] = capability_bindings
    return doc


def http_profile():
    return profile(environment="sandbox", connectors=[connector(
        id="erp", kind="http", provider="Existing company API",
        settings={"base_url": INTERNAL_URL, "timeout_seconds": 5}, credential_ref="ACME_ERP_KEY")],
        bindings={"read": "erp", "write": "erp", "verify": "erp"})


class ProfileDir:
    def __init__(self, *docs):
        self._dir = TemporaryDirectory()
        for i, doc in enumerate(docs):
            Path(self._dir.name, f"{i}.json").write_text(json.dumps(doc))

    def __enter__(self):
        return self._dir.name

    def __exit__(self, *exc):
        self._dir.cleanup()


def start_server_process(config_path, **extra_env):
    env = {**os.environ, "GATEWAY_DB_PATH": ":memory:", "GATEWAY_COMPANY_CONFIG": config_path, **extra_env}
    return subprocess.run([sys.executable, "-c", "from gateway.app import app"], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=60)


class FailClosedStartupTests(TestCase):
    def assert_refused(self, result, *absent):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertRegex(result.stderr, r"(RuntimeError|ValidationError|ValueError|FileNotFoundError)")
        for value in absent:
            self.assertNotIn(value, result.stderr)

    def test_http_connector_without_the_required_guarantees_refuses_startup(self):
        with ProfileDir(http_profile()) as path:
            result = start_server_process(path, ACME_ERP_KEY=SECRET_VALUE)
        self.assert_refused(result, SECRET_VALUE, INTERNAL_URL)
        self.assertIn("will not fall back to demo commerce", result.stderr)

    def test_connector_kind_with_no_implementation_refuses_startup_even_with_its_credential_set(self):
        doc = http_profile()
        doc["connectors"][0]["kind"] = "shopify"
        with ProfileDir(doc) as path:
            result = start_server_process(path, ACME_ERP_KEY=SECRET_VALUE)
        self.assert_refused(result, SECRET_VALUE, INTERNAL_URL)
        self.assertIn("No connector implementation is registered for: maison_demo:erp (shopify)", result.stderr)

    def test_one_unimplemented_company_refuses_the_whole_gateway(self):
        with ProfileDir(profile(), http_profile() | {"tenant_id": "other_demo"}) as path:
            self.assert_refused(start_server_process(path, ACME_ERP_KEY=SECRET_VALUE), SECRET_VALUE)

    def test_non_mock_profile_cannot_bind_the_demo_connector(self):
        for environment in ("sandbox", "live"):
            with self.subTest(environment=environment), ProfileDir(profile(environment=environment)) as path:
                self.assert_refused(start_server_process(path))

    def test_missing_or_empty_profile_source_refuses_instead_of_using_demo_profiles(self):
        with TemporaryDirectory() as empty:
            for path in (empty, str(Path(empty, "missing.json"))):
                with self.subTest(path=path):
                    self.assert_refused(start_server_process(path))

    def test_disabled_connector_leaves_the_gateway_running_for_other_companies(self):
        doc = http_profile()
        doc["connectors"][0]["enabled"] = False
        with ProfileDir(doc) as path:
            result = start_server_process(path, ACME_ERP_KEY=SECRET_VALUE)
        # The company's capabilities fail closed on their own; startup is not a global kill switch.
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(SECRET_VALUE, result.stderr)

    def test_production_mode_still_refuses_with_a_valid_mock_profile(self):
        with ProfileDir(profile()) as path:
            self.assert_refused(start_server_process(path, GATEWAY_DEMO="false"))

    def test_rejected_inline_secret_is_not_echoed_in_startup_error(self):
        with ProfileDir(profile(connectors=[connector(settings={"api_key": SECRET_VALUE})])) as path:
            self.assert_refused(start_server_process(path), SECRET_VALUE)

    def test_capability_binding_for_a_capability_that_is_not_enabled_refuses_startup(self):
        doc = profile(capabilities=["orders.track"], bindings={"read": "shop"},
                      capability_bindings={"returns.create": {"write": "shop"}})
        with ProfileDir(doc) as path:
            self.assert_refused(start_server_process(path))

    def test_capability_binding_to_an_unknown_connector_refuses_startup(self):
        with ProfileDir(profile(capability_bindings={"returns.create": {"write": "nowhere"}})) as path:
            self.assert_refused(start_server_process(path))

    def test_every_explicit_binding_must_name_a_connector_with_that_role(self):
        readonly = connector(id="readonly", provider="Read-only replica", roles=["read"])
        cases = {
            "default shadowed by every override": profile(
                bindings={"read": "shop", "write": "ghost", "verify": "shop"},
                capability_bindings={"returns.create": {"write": "shop"}}),
            "default role no enabled capability uses": profile(
                capabilities=["orders.track"], connectors=[connector(), readonly],
                bindings={"read": "shop", "write": "readonly"}),
            "override to a connector without the role": profile(
                connectors=[connector(), readonly], capability_bindings={"returns.create": {"write": "readonly"}}),
        }
        for name, doc in cases.items():
            with self.subTest(name), ProfileDir(doc) as path:
                self.assert_refused(start_server_process(path))

    def test_valid_mock_profile_starts(self):
        with ProfileDir(profile()) as path:
            result = start_server_process(path)
        self.assertEqual(result.returncode, 0, result.stderr)


class InlineSecretTests(TestCase):
    """The profile contract: credential references only, never secret values."""

    def assert_rejected(self, settings):
        doc = profile(connectors=[connector(settings=settings)])
        with self.assertRaises(ValidationError):
            CompanyProfile.model_validate(doc)

    def test_hinted_secret_keys_are_rejected(self):
        for key in ("api_key", "webhook_secret", "Auth-Token", "client_password"):
            with self.subTest(key=key):
                self.assert_rejected({key: SECRET_VALUE})

    def test_secret_values_under_unhinted_keys_are_rejected(self):
        for settings in ({"signing_key": SECRET_VALUE}, {"private_key": SECRET_VALUE},
                         {"base_url": SECRET_URL}, {"bearer": SECRET_VALUE}):
            with self.subTest(settings=settings):
                self.assert_rejected(settings)


    def test_compound_secret_names_are_rejected(self):
        for key in ("clientsecret", "authtoken", "APISecret", "refreshToken", "privatekey", "signingKey"):
            with self.subTest(key=key):
                self.assert_rejected({key: SECRET_VALUE})

    def test_ordinary_settings_are_still_accepted(self):
        settings = {"region": "eu-1", "timeout_seconds": 5, "shop_domain": "maison.example", "page_size": 50,
                    "base_url": INTERNAL_URL}
        doc = profile(environment="sandbox", connectors=[connector(kind="http", settings=settings)])
        self.assertEqual(CompanyProfile.model_validate(doc).connectors[0].settings, settings)

class WorkspaceAndCapabilityTests(TestCase):
    def start(self, *docs):
        self._profiles = ProfileDir(*docs)
        path = self._profiles.__enter__()
        self.addCleanup(self._profiles.__exit__, None, None, None)
        self.app = create_app(settings=Settings(db_path=":memory:", company_config=path))
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def submit(self, headers, capability, inputs):
        return self.client.post("/v1/intents", headers={**headers, "Idempotency-Key": str(uuid4())},
                                json={"capability": capability, "input": inputs, "constraints": {"max_fee_cents": 0}})

    def provider_returns(self):
        with self.app.state.store.tx() as conn:
            return conn.execute("SELECT COUNT(*) FROM returns").fetchone()[0]

    def intents(self):
        with self.app.state.store.tx() as conn:
            return conn.execute("SELECT COUNT(*) FROM intents").fetchone()[0]

    def test_workspace_carries_no_settings_urls_or_credential_refs(self):
        settings = {"base_url": "https://shop.internal.example/api", "region": "eu-1", "timeout_seconds": 3}
        self.start(profile(connectors=[connector(settings=settings, credential_ref="MAISON_SHOP_KEY")]))
        os.environ["MAISON_SHOP_KEY"] = SECRET_VALUE
        self.addCleanup(os.environ.pop, "MAISON_SHOP_KEY", None)
        response = self.client.get("/v1/workspace", headers=OPERATOR)
        self.assertEqual(response.status_code, 200, response.text)
        text = response.text
        for value in (SECRET_VALUE, "MAISON_SHOP_KEY", "https://", "shop.internal.example", "eu-1", "settings",
                      "credential"):
            self.assertNotIn(value, text)
        self.assertEqual(set(response.json()["connectors"][0]),
                         {"id", "kind", "provider", "roles", "capabilities", "status"})

    def test_no_other_route_echoes_profile_settings(self):
        self.start(profile(connectors=[connector(settings={"base_url": "https://shop.internal.example/api"},
                                                 credential_ref="MAISON_SHOP_KEY")]))
        intent = self.submit(AGENT, "orders.track", {"order_id": "ord_1001"}).json()
        for path, headers in (("/v1/capabilities", AGENT), ("/v1/capabilities", OPERATOR), ("/v1/policies", OPERATOR),
                              ("/v1/metrics", OPERATOR), ("/v1/intents", OPERATOR),
                              (f"/v1/intents/{intent['id']}", AGENT), ("/openapi.json", {})):
            with self.subTest(path=path):
                text = self.client.get(path, headers=headers).text
                self.assertNotIn("shop.internal.example", text)
                self.assertNotIn("MAISON_SHOP_KEY", text)

    def test_agents_and_unauthenticated_callers_cannot_read_the_workspace(self):
        self.start(profile())
        self.assertIn(self.client.get("/v1/workspace").status_code, (401, 403))
        for headers in (AGENT, OTHER_AGENT):
            response = self.client.get("/v1/workspace", headers=headers)
            self.assertEqual(response.status_code, 403, response.text)
            self.assertNotIn("Maison", response.text)

    def test_disabled_capability_is_hidden_and_refused_before_any_record_or_write(self):
        self.start(profile(capabilities=["products.search", "orders.track"], bindings={"read": "shop"}))
        listed = [c["id"] for c in self.client.get("/v1/capabilities", headers=AGENT).json()["capabilities"]]
        self.assertNotIn("returns.create", listed)
        before = self.intents()
        response = self.submit(AGENT, "returns.create", {"order_id": "ord_1001", "reason": "too small"})
        self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(response.json()["detail"]["code"], "capability_not_enabled")
        self.assertEqual((self.intents(), self.provider_returns()), (before, 0))
        self.assertEqual(self.submit(AGENT, "orders.track", {"order_id": "ord_1001"}).json()["status"], "succeeded")

    def test_disabled_capability_refusal_does_not_depend_on_input_validity(self):
        self.start(profile(capabilities=["orders.track"], bindings={"read": "shop"}))
        for inputs in ({}, {"order_id": "ord_2001", "reason": "x"}, {"order_id": "ord_1001", "reason": "ok"}):
            with self.subTest(inputs=inputs):
                response = self.submit(AGENT, "returns.create", inputs)
                self.assertEqual(response.status_code, 403, response.text)
                self.assertNotIn("ord_2001", response.text)

    def test_tenant_without_a_profile_gets_no_capabilities(self):
        self.start(profile())
        self.assertEqual(self.client.get("/v1/capabilities", headers=OTHER_AGENT).json()["capabilities"], [])
        response = self.submit(OTHER_AGENT, "orders.track", {"order_id": "ord_2001"})
        self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(response.json()["detail"]["code"], "capability_not_enabled")

    def returns_desk_profile(self, enabled):
        return profile(connectors=[connector(), connector(id="returns_desk", provider="Returns desk", enabled=enabled)],
                       capability_bindings={"returns.create": {"write": "returns_desk"}})

    def test_capability_bound_to_a_disabled_connector_is_hidden_and_refused(self):
        self.start(self.returns_desk_profile(enabled=False))
        listed = [c["id"] for c in self.client.get("/v1/capabilities", headers=AGENT).json()["capabilities"]]
        self.assertEqual(sorted(listed), ["orders.track", "products.search"])
        before = self.intents()
        response = self.submit(AGENT, "returns.create", {"order_id": "ord_1001", "reason": "too small"})
        self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(response.json()["detail"]["code"], "capability_not_enabled")
        self.assertEqual((self.intents(), self.provider_returns()), (before, 0))
        workspace = self.client.get("/v1/workspace", headers=OPERATOR).json()
        served = {c["id"]: c for c in workspace["connectors"]}
        self.assertEqual(served["returns_desk"]["status"], "disabled", workspace)
        self.assertIn("returns.create", served["returns_desk"]["capabilities"], workspace)

    def test_capability_bound_to_an_enabled_override_connector_still_runs(self):
        self.start(self.returns_desk_profile(enabled=True))
        listed = [c["id"] for c in self.client.get("/v1/capabilities", headers=AGENT).json()["capabilities"]]
        self.assertIn("returns.create", listed)
        created = self.submit(AGENT, "returns.create", {"order_id": "ord_1001", "reason": "too small"}).json()
        self.assertEqual(created["status"], "pending_approval", created)

    def plan_return_then_disable_it(self):
        self.start(profile())
        created = self.submit(AGENT, "returns.create", {"order_id": "ord_1001", "reason": "too small"}).json()
        self.assertEqual(created["status"], "pending_approval", created)
        # Simulates the company turning the capability off between planning and approval.
        self.app.state.profiles["maison_demo"] = CompanyProfile.model_validate(
            profile(capabilities=["products.search", "orders.track"], bindings={"read": "shop"}))
        return created

    def test_approval_is_refused_once_the_company_disables_the_capability(self):
        created = self.plan_return_then_disable_it()
        response = self.client.post(f"/v1/intents/{created['id']}/approval", headers=OPERATOR, json={
            "decision": "approve", "plan_hash": created["approval"]["plan_hash"]})
        self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(response.json()["detail"]["code"], "capability_not_enabled")
        self.assertEqual(self.provider_returns(), 0)
        status = self.client.get(f"/v1/intents/{created['id']}", headers=OPERATOR).json()["status"]
        self.assertEqual(status, "pending_approval")

    def test_operator_can_still_deny_a_plan_whose_capability_was_disabled(self):
        created = self.plan_return_then_disable_it()
        response = self.client.post(f"/v1/intents/{created['id']}/approval", headers=OPERATOR, json={
            "decision": "deny", "plan_hash": created["approval"]["plan_hash"]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "denied")
        self.assertEqual(self.provider_returns(), 0)

    def test_replayed_approval_after_a_disable_returns_the_recorded_outcome_without_another_write(self):
        self.start(profile())
        created = self.submit(AGENT, "returns.create", {"order_id": "ord_1001", "reason": "too small"}).json()
        decision = {"decision": "approve", "plan_hash": created["approval"]["plan_hash"]}
        first = self.client.post(f"/v1/intents/{created['id']}/approval", headers=OPERATOR, json=decision)
        self.assertEqual(first.json()["status"], "succeeded", first.text)
        self.app.state.profiles["maison_demo"] = CompanyProfile.model_validate(
            profile(capabilities=["products.search", "orders.track"], bindings={"read": "shop"}))
        replay = self.client.post(f"/v1/intents/{created['id']}/approval", headers=OPERATOR, json=decision)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual((replay.json()["status"], replay.json()["receipt"]), ("succeeded", first.json()["receipt"]))
        self.assertEqual(self.provider_returns(), 1)

    def test_idempotent_replay_after_a_disable_returns_the_stored_intent_but_a_new_key_is_refused(self):
        self.start(profile())
        request = {"capability": "returns.create", "input": {"order_id": "ord_1001", "reason": "too small"},
                   "constraints": {"max_fee_cents": 0}}
        keyed = {**AGENT, "Idempotency-Key": "return-ord-1001"}
        created = self.client.post("/v1/intents", headers=keyed, json=request).json()
        self.assertEqual(created["status"], "pending_approval", created)
        self.app.state.profiles["maison_demo"] = CompanyProfile.model_validate(
            profile(capabilities=["products.search", "orders.track"], bindings={"read": "shop"}))
        before = self.intents()
        replay = self.client.post("/v1/intents", headers=keyed, json=request)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual(replay.json()["id"], created["id"])
        fresh = self.client.post("/v1/intents", headers={**AGENT, "Idempotency-Key": "return-ord-1001-b"}, json=request)
        self.assertEqual(fresh.status_code, 403, fresh.text)
        self.assertEqual(fresh.json()["detail"]["code"], "capability_not_enabled")
        self.assertEqual((self.intents(), self.provider_returns()), (before, 0))


class MissingCredentialTests(TestCase):
    """CP 06 at the registry; `tests/e2e/test_http_company.py` repeats it through the running gateway."""

    def bind(self, environ):
        doc = http_profile()
        doc["connectors"][0]["settings"].update(idempotent_writes=True, lookup_by_operation=True)
        registry = ConnectorRegistry.from_profile(doc, {"http": http_factory}, credentials=environ.get)
        return CompanyProfile.model_validate(doc), registry.tenant("maison_demo")

    def test_http_connector_without_its_credential_serves_no_capability(self):
        for environ in ({}, {"OTHER_KEY": SECRET_VALUE}, {"ACME_ERP_KEY": ""}):
            with self.subTest(environ=environ):
                company, tenant = self.bind(environ)
                self.assertEqual(tenant.status, {"erp": "missing_credentials"})
                self.assertEqual(tenant.descriptors, {})
                for capability in company.capabilities:
                    self.assertFalse(tenant.available(capability))
                    with self.assertRaises(ConnectorUnavailable):
                        tenant.binding(capability, "read")

    def test_workspace_reports_a_missing_credential_without_naming_it(self):
        company, _ = self.bind({})
        self.assertEqual(company.available_capabilities(environ={}), frozenset())
        workspace = company.workspace(policy_version=1, environ={})
        self.assertEqual([c["status"] for c in workspace["connectors"]], ["missing_credentials"])
        text = json.dumps(workspace)
        for value in ("ACME_ERP_KEY", INTERNAL_URL, "erp.sandbox.example.com"):
            self.assertNotIn(value, text)

    def test_http_connector_with_its_credential_serves_every_capability(self):
        company, tenant = self.bind({"ACME_ERP_KEY": SECRET_VALUE})
        self.addCleanup(tenant.reader("orders.track").close)
        self.assertEqual(tenant.status, {"erp": "configured"})
        self.assertEqual(company.available_capabilities(environ={"ACME_ERP_KEY": SECRET_VALUE}),
                         frozenset(company.capabilities))
        self.assertTrue(all(tenant.available(c) for c in company.capabilities))
        self.assertNotIn(SECRET_VALUE, repr(tenant))

    def test_empty_credential_is_reported_missing_by_the_profile_as_well_as_the_registry(self):
        # Finding F-04: CompanyProfile once checked only that the variable existed, so "" counted as configured.
        company, tenant = self.bind({"ACME_ERP_KEY": ""})
        self.assertEqual(tenant.status, {"erp": "missing_credentials"})
        self.assertEqual(company.available_capabilities(environ={"ACME_ERP_KEY": ""}), frozenset())
