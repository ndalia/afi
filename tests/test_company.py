"""Per-company profiles: validation, fail-closed startup and the workspace view."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from fastapi.testclient import TestClient
from pydantic import ValidationError

from gateway.app import create_app
from gateway.company import DEMO_PROFILES, CompanyProfile, load_profiles
from gateway.config import Settings

EXAMPLE = Path(__file__).resolve().parents[1] / "companies" / "example-http.json"
OPERATOR = {"Authorization": "Bearer demo-operator-key"}
AGENT = {"Authorization": "Bearer demo-agent-key"}


def profile(**changes):
    doc = json.loads(EXAMPLE.read_text())
    doc.update(changes)
    return doc


class ProfileValidationTests(TestCase):
    def test_example_profile_splits_read_write_and_verify_across_company_systems(self):
        p = CompanyProfile.model_validate(profile())
        self.assertEqual(tuple(p.connector_for("returns.create", r).id for r in ("read", "write", "verify")),
                         ("erp_api", "returns_hook", "erp_api"))

    def test_write_capability_requires_write_and_verify_bindings(self):
        for role in ("write", "verify"):
            bindings = {"read": "erp_api", "write": "returns_hook", "verify": "erp_api"}
            del bindings[role]
            with self.assertRaisesRegex(ValidationError, f"needs a {role} binding"):
                CompanyProfile.model_validate(profile(bindings=bindings))

    def test_read_only_company_needs_no_write_path(self):
        p = CompanyProfile.model_validate(profile(capabilities=["products.search", "orders.track"],
                                                  bindings={"read": "erp_api"}))
        self.assertIsNone(p.connector_for("orders.track", "write"))
        for bindings in ({"read": "erp_api", "write": "ghost"}, {"read": "erp_api", "verify": "returns_hook"}):
            with self.assertRaises(ValidationError, msg=bindings):
                CompanyProfile.model_validate(profile(capabilities=["orders.track"], bindings=bindings))

    def test_shadowed_default_bindings_are_still_validated(self):
        with self.assertRaisesRegex(ValidationError, "not a configured connector"):
            CompanyProfile.model_validate(profile(
                capabilities=["orders.track"], bindings={"read": "ghost"},
                capability_bindings={"orders.track": {"read": "erp_api"}}))

    def test_capability_bindings_override_defaults_per_capability(self):
        doc = profile(capability_bindings={"products.search": {"read": "returns_hook"}})
        doc["connectors"][1]["roles"] = ["read", "write"]
        p = CompanyProfile.model_validate(doc)
        self.assertEqual(p.connector_for("products.search", "read").id, "returns_hook")
        self.assertEqual(p.connector_for("orders.track", "read").id, "erp_api")
        with self.assertRaisesRegex(ValidationError, "capabilities not enabled"):
            CompanyProfile.model_validate(profile(capabilities=["orders.track"], bindings={"read": "erp_api"},
                                                  capability_bindings={"returns.create": {"write": "returns_hook"}}))

    def test_capabilities_need_every_bound_connector_enabled_and_credentialed(self):
        p = CompanyProfile.model_validate(profile())
        self.assertEqual(p.available_capabilities(environ={}), frozenset())
        self.assertEqual(p.available_capabilities(environ={"EXAMPLE_CO_ERP_KEY": "x"}),
                         {"products.search", "orders.track"})
        doc = profile()
        doc["connectors"][1]["enabled"] = False
        p = CompanyProfile.model_validate(doc)
        both = {"EXAMPLE_CO_ERP_KEY": "x", "EXAMPLE_CO_HOOK_KEY": "y"}
        self.assertNotIn("returns.create", p.available_capabilities(environ=both))

    def test_binding_must_name_a_connector_with_that_role(self):
        with self.assertRaisesRegex(ValidationError, "does not declare the write role"):
            CompanyProfile.model_validate(profile(bindings={"read": "erp_api", "write": "erp_api", "verify": "erp_api"}))
        with self.assertRaisesRegex(ValidationError, "not a configured connector"):
            CompanyProfile.model_validate(profile(bindings={"read": "nope", "write": "returns_hook", "verify": "erp_api"}))

    def test_secrets_must_be_references_not_settings(self):
        doc = profile()
        doc["connectors"][0]["settings"]["api_key"] = "sk_live_123"
        with self.assertRaisesRegex(ValidationError, "use credential_ref"):
            CompanyProfile.model_validate(doc)

    def test_secret_detection_covers_key_name_variants_and_url_userinfo(self):
        for key, value in [("signing_key", "x"), ("privateKey", "x"), ("bearer", "x"), ("X-Api-Key", "x"),
                           ("clientsecret", "x"), ("authtoken", "x"), ("APISecret", "x"),
                           ("base_url", "https://user:pw@erp.example.com")]:
            doc = profile()
            doc["connectors"][0]["settings"] = {key: value}
            with self.assertRaises(ValidationError, msg=key):
                CompanyProfile.model_validate(doc)
        doc = profile()
        doc["connectors"][0]["settings"] = {"base_url": "https://erp.example.com/v1?email=ops@example.com",
                                            "timeout_seconds": 5, "monkey_patch": False}
        CompanyProfile.model_validate(doc)

    def test_rejected_secret_value_never_appears_in_the_error(self):
        doc = profile()
        doc["connectors"][0]["settings"] = {"api_key": "sk_live_do_not_print"}
        with self.assertRaises(ValidationError) as caught:
            CompanyProfile.model_validate(doc)
        self.assertNotIn("sk_live_do_not_print", str(caught.exception))

    def test_demo_connectors_only_in_mock_profiles(self):
        demo = DEMO_PROFILES["maison_demo"].model_dump(mode="json")
        for environment in ("sandbox", "live"):
            with self.assertRaisesRegex(ValidationError, "cannot use demo connectors"):
                CompanyProfile.model_validate({**demo, "environment": environment})
        with self.assertRaisesRegex(ValidationError, "may only use demo connectors"):
            CompanyProfile.model_validate(profile(environment="mock"))

    def test_only_usd_and_known_capabilities_in_v1(self):
        with self.assertRaises(ValidationError):
            CompanyProfile.model_validate(profile(currency="EUR"))
        with self.assertRaises(ValidationError):
            CompanyProfile.model_validate(profile(capabilities=["payments.refund"]))

    def test_load_profiles_from_directory_rejects_duplicate_tenants(self):
        with TemporaryDirectory() as temp:
            for name in ("a.json", "b.json"):
                (Path(temp) / name).write_text(EXAMPLE.read_text())
            with self.assertRaisesRegex(ValueError, "Duplicate company profile"):
                load_profiles(temp)
            (Path(temp) / "b.json").unlink()
            self.assertEqual(list(load_profiles(temp)), ["example_co"])

    def test_connector_status_needs_a_non_empty_credential(self):
        p = CompanyProfile.model_validate(profile())
        erp = p.connector_for("orders.track", "read")
        self.assertEqual(p.connector_status(erp, environ={}), "missing_credentials")
        self.assertEqual(p.connector_status(erp, environ={"EXAMPLE_CO_ERP_KEY": ""}), "missing_credentials")
        self.assertNotIn("orders.track", p.available_capabilities(environ={"EXAMPLE_CO_ERP_KEY": ""}))
        self.assertEqual(p.connector_status(erp, environ={"EXAMPLE_CO_ERP_KEY": "x"}), "configured")


def demo_profile_dir(temp, **changes):
    doc = DEMO_PROFILES["maison_demo"].model_dump(mode="json")
    doc.update(changes)
    (Path(temp) / "maison.json").write_text(json.dumps(doc))
    return temp


class WorkspaceHttpTests(TestCase):
    def client(self, **settings):
        client = TestClient(create_app(settings=Settings(**{"db_path": ":memory:", **settings})))
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        return client

    def test_operator_sees_company_systems_without_credentials_or_urls(self):
        response = self.client().get("/v1/workspace", headers=OPERATOR)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual((body["tenant_id"], body["environment"], body["currency"], body["policy_version"]),
                         ("maison_demo", "mock", "USD", 1))
        self.assertEqual(body["connectors"], [{
            "id": "demo_commerce", "kind": "demo", "provider": "Local demo commerce",
            "roles": ["read", "write", "verify"],
            "capabilities": ["products.search", "orders.track", "returns.create"], "status": "configured"}])

    def test_workspace_view_never_carries_settings_or_credential_refs(self):
        p = CompanyProfile.model_validate(profile())
        text = json.dumps(p.workspace(policy_version=1, environ={}))
        for leaked in ("https://", "EXAMPLE_CO_ERP_KEY", "credential_ref", "settings", "base_url"):
            self.assertNotIn(leaked, text)

    def test_agents_cannot_read_the_workspace(self):
        client = self.client()
        self.assertEqual(client.get("/v1/workspace", headers=AGENT).status_code, 403)
        self.assertEqual(client.get("/v1/workspace").status_code, 401)

    def test_startup_refuses_connector_kinds_without_an_implementation(self):
        with TemporaryDirectory() as temp:
            doc = CompanyProfile.model_validate(json.loads(EXAMPLE.read_text())).model_dump(mode="json")
            doc["connectors"][0]["kind"] = "shopify"
            path = Path(temp, "shopify.json")
            path.write_text(json.dumps(doc))
            with self.assertRaisesRegex(RuntimeError, "will not fall back to demo commerce"):
                create_app(settings=Settings(db_path=":memory:", company_config=str(path)))

    def test_http_company_without_its_credentials_serves_no_capability(self):
        client = self.client(company_config=str(EXAMPLE))
        self.assertEqual(client.get("/v1/capabilities", headers=AGENT).json()["capabilities"], [])
        self.assertEqual(client.app.state.registry.tenant("example_co").status,
                         {"erp_api": "missing_credentials", "returns_hook": "missing_credentials"})

    def test_disabled_connector_stops_its_capabilities(self):
        with TemporaryDirectory() as temp:
            doc = DEMO_PROFILES["maison_demo"].model_dump(mode="json")
            doc["connectors"][0]["enabled"] = False
            client = self.client(company_config=demo_profile_dir(temp, connectors=doc["connectors"]))
            self.assertEqual(client.get("/v1/capabilities", headers=AGENT).json()["capabilities"], [])
            self.assertEqual(client.get("/v1/workspace", headers=OPERATOR).json()["connectors"][0]["status"], "disabled")

    def test_pending_return_cannot_be_approved_after_the_company_disables_returns(self):
        with TemporaryDirectory() as temp:
            client = self.client(db_path=str(Path(temp) / "g.db"))
            created = client.post("/v1/intents", headers={**AGENT, "Idempotency-Key": "k1"}, json={
                "capability": "returns.create", "input": {"order_id": "ord_1001", "reason": "Too small"}}).json()
            self.assertEqual(created["status"], "pending_approval", created)
            client.__exit__(None, None, None)
            restarted = self.client(db_path=str(Path(temp) / "g.db"), company_config=demo_profile_dir(
                temp, capabilities=["products.search", "orders.track"]))
            response = restarted.post(f"/v1/intents/{created['id']}/approval", headers=OPERATOR, json={
                "decision": "approve", "plan_hash": created["approval"]["plan_hash"]})
            self.assertEqual(response.status_code, 403, response.text)
            self.assertEqual(restarted.get(f"/v1/intents/{created['id']}", headers=AGENT).json()["status"],
                             "pending_approval")

    def test_replayed_approval_returns_the_recorded_outcome_after_a_disable(self):
        with TemporaryDirectory() as temp:
            client = self.client(db_path=str(Path(temp) / "g.db"))
            created = client.post("/v1/intents", headers={**AGENT, "Idempotency-Key": "k1"}, json={
                "capability": "returns.create", "input": {"order_id": "ord_1001", "reason": "Too small"}}).json()
            body = {"decision": "approve", "plan_hash": created["approval"]["plan_hash"]}
            first = client.post(f"/v1/intents/{created['id']}/approval", headers=OPERATOR, json=body)
            self.assertEqual(first.status_code, 200, first.text)
            client.__exit__(None, None, None)
            restarted = self.client(db_path=str(Path(temp) / "g.db"), company_config=demo_profile_dir(
                temp, capabilities=["products.search", "orders.track"]))
            replay = restarted.post(f"/v1/intents/{created['id']}/approval", headers=OPERATOR, json=body)
            self.assertEqual(replay.status_code, 200, replay.text)
            self.assertEqual(replay.json()["status"], first.json()["status"])
            create_replay = restarted.post("/v1/intents", headers={**AGENT, "Idempotency-Key": "k1"}, json={
                "capability": "returns.create", "input": {"order_id": "ord_1001", "reason": "Too small"}})
            self.assertEqual(create_replay.status_code, 200, create_replay.text)
            self.assertEqual(create_replay.json()["id"], created["id"])
            fresh = restarted.post("/v1/intents", headers={**AGENT, "Idempotency-Key": "k2"}, json={
                "capability": "returns.create", "input": {"order_id": "ord_1001", "reason": "Too small"}})
            self.assertEqual(fresh.status_code, 403, fresh.text)

    def test_capabilities_not_enabled_for_the_company_are_hidden_and_refused(self):
        read_only = DEMO_PROFILES["maison_demo"].model_dump(mode="json")
        read_only["capabilities"] = ["products.search"]
        with TemporaryDirectory() as temp:
            (Path(temp) / "maison.json").write_text(json.dumps(read_only))
            client = self.client(company_config=temp)
            ids = [c["id"] for c in client.get("/v1/capabilities", headers=AGENT).json()["capabilities"]]
            self.assertEqual(ids, ["products.search"])
            response = client.post("/v1/intents", headers={**AGENT, "Idempotency-Key": "k1"}, json={
                "capability": "returns.create", "input": {"order_id": "ord_1001", "reason": "Too small"}})
            self.assertEqual(response.status_code, 403, response.text)
            self.assertEqual(response.json()["detail"]["code"], "capability_not_enabled")
            other = client.get("/v1/capabilities", headers={"Authorization": "Bearer demo-other-agent-key"})
            self.assertEqual(other.json()["capabilities"], [])
