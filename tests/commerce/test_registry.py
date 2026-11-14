"""Per-tenant connector binding: profiles map each capability role to a company connector."""
from unittest import TestCase, main

from gateway.commerce import (CONTRACT_VERSION, CommerceContext, ConnectorConfigError, ConnectorRegistry,
                              ConnectorUnavailable, Guarantees, ReturnRecord, Role)

SAFE = Guarantees(idempotent_by_key=True, lookup_by_key=True)


class Reader:
    guarantees = Guarantees()

    def __init__(self, spec, credential):
        self.spec, self.credential = spec, credential

    def search_products(self, ctx, query):
        return []

    def get_order(self, ctx, order_id):
        return None

    def order_evidence(self, ctx, order_id):
        return None


class Writer:
    guarantees = SAFE

    def __init__(self, spec, credential):
        self.spec, self.credential = spec, credential

    def create_return(self, ctx, request):
        raise AssertionError("not dispatched in registry tests")


class Verifier(Writer):
    def find_return(self, ctx, operation_key):
        return None


class UnsafeWriter(Writer):
    guarantees = Guarantees(idempotent_by_key=False, lookup_by_key=False)


FACTORIES = {"erp": Reader, "hook": Writer, "system-of-record": Verifier, "unsafe": UnsafeWriter}


def profile(**changes):
    base = {
        "tenant_id": "acme", "display_name": "Acme", "environment": "sandbox", "currency": "USD",
        "capabilities": ["products.search", "orders.track", "returns.create"],
        "connectors": [
            {"id": "acme-erp", "kind": "erp", "provider": "Acme ERP", "roles": ["read"], "credential_ref": "ACME_TOKEN"},
            {"id": "acme-zap", "kind": "hook", "provider": "Zapier", "roles": ["write"],
             "credential_ref": "ACME_ZAP_TOKEN"},
            {"id": "acme-oms", "kind": "system-of-record", "provider": "Acme OMS", "roles": ["write", "verify"], "credential_ref": "ACME_TOKEN"},
        ],
        "bindings": {"read": "acme-erp", "write": "acme-zap", "verify": "acme-oms"},
    }
    return {**base, **changes}


def build(value, credentials=None):
    secrets = {"ACME_ZAP_TOKEN": "test-token", "ACME_TOKEN": "t"} if credentials is None else credentials
    return ConnectorRegistry.from_profile(value, FACTORIES, credentials=secrets.get)


class RegistryTests(TestCase):
    def test_each_role_resolves_to_its_company_connector(self):
        acme = build(profile()).tenant("acme")
        self.assertEqual(acme.binding("orders.track", Role.READ), "acme-erp")
        self.assertIsInstance(acme.reader("returns.create"), Reader)
        self.assertEqual(acme.writer("returns.create").spec.id, "acme-zap")
        self.assertEqual(acme.writer("returns.create").credential, "test-token")
        pin = acme.pin("returns.create")
        self.assertEqual({k: pin[k] for k in ("write", "verify", "contract_version")},
                         {"write": "acme-zap", "verify": "acme-oms", "contract_version": CONTRACT_VERSION})
        self.assertEqual(pin["verify_fingerprint"], acme.descriptors["acme-oms"].fingerprint)

    def test_capability_bindings_override_tenant_defaults(self):
        acme = build(profile(capability_bindings={"returns.create": {"write": "acme-oms"}})).tenant("acme")
        self.assertEqual(acme.pin("returns.create")["write"], "acme-oms")
        self.assertEqual(acme.binding("returns.create", Role.READ), "acme-erp")

    def test_pinned_verifier_survives_rebinding_and_never_falls_back(self):
        pin = build(profile()).tenant("acme").pin("returns.create")
        rebound = build(profile(capability_bindings={"returns.create": {"verify": "acme-oms"}},
                                connectors=profile()["connectors"] + [
                                    {"id": "acme-oms-2", "kind": "system-of-record", "provider": "New OMS",
                                     "roles": ["verify"], "credential_ref": "ACME_TOKEN"}]))
        verifier = rebound.tenant("acme").pinned_verifier(pin)
        self.assertEqual(verifier.spec.id, "acme-oms")
        without = profile(connectors=[c for c in profile()["connectors"] if c["id"] != "acme-oms"] + [
            {"id": "acme-oms-2", "kind": "system-of-record", "provider": "New OMS", "roles": ["write", "verify"], "credential_ref": "ACME_TOKEN"}],
            bindings={"read": "acme-erp", "write": "acme-zap", "verify": "acme-oms-2"})
        with self.assertRaises(ConnectorUnavailable):
            build(without).tenant("acme").pinned_verifier(pin)
        with self.assertRaises(ConnectorUnavailable):
            build(profile()).tenant("acme").pinned_verifier({**pin, "contract_version": "0"})

    def test_repointed_connector_id_does_not_serve_pinned_operations(self):
        pin = build(profile()).tenant("acme").pin("returns.create")
        connectors = [c for c in profile()["connectors"] if c["id"] != "acme-oms"] + [
            {"id": "acme-oms", "kind": "system-of-record", "provider": "Other OMS", "roles": ["write", "verify"], "credential_ref": "ACME_TOKEN"}]
        repointed = build(profile(connectors=connectors)).tenant("acme")
        with self.assertRaises(ConnectorUnavailable):
            repointed.pinned_verifier(pin)
        self.assertEqual(repointed.pinned_writer(pin).spec.id, "acme-zap")
        verify_only = [c for c in profile()["connectors"] if c["id"] != "acme-oms"] + [
            {"id": "acme-oms", "kind": "system-of-record", "provider": "Acme OMS", "roles": ["verify"], "credential_ref": "ACME_TOKEN"}]
        narrowed = build(profile(connectors=verify_only, bindings={"read": "acme-erp", "write": "acme-zap",
                                                                    "verify": "acme-oms"})).tenant("acme")
        self.assertEqual(narrowed.pinned_verifier(pin).spec.id, "acme-oms")

    def test_tenants_are_isolated(self):
        other = profile(tenant_id="globex", capabilities=["products.search"],
                        connectors=[{"id": "globex-erp", "kind": "erp", "provider": "Globex", "roles": ["read"], "credential_ref": "ACME_TOKEN"}],
                        bindings={"read": "globex-erp"})
        registry = ConnectorRegistry.from_profiles([profile(), other], FACTORIES,
                                                   credentials={"ACME_ZAP_TOKEN": "t", "ACME_TOKEN": "t"}.get)
        self.assertEqual(registry.tenant_ids, {"acme", "globex"})
        with self.assertRaises(ConnectorUnavailable):
            registry.tenant("globex").writer("returns.create")
        with self.assertRaises(ConnectorUnavailable):
            registry.tenant("initech")
        with self.assertRaises(ConnectorConfigError):
            ConnectorRegistry.from_profiles([profile(), profile()], FACTORIES, credentials={"ACME_ZAP_TOKEN": "t", "ACME_TOKEN": "t"}.get)

    def test_unsafe_profiles_fail_closed(self):
        connectors = profile()["connectors"]
        cases = {
            "unknown kind": (profile(connectors=connectors + [
                {"id": "x", "kind": "ftp", "provider": "x", "roles": ["read"], "credential_ref": "ACME_TOKEN"}]), None),
            "unbound role": (profile(bindings={"read": "acme-erp", "write": "acme-zap"}), None),
            "role not declared": (profile(bindings={"read": "acme-zap", "write": "acme-zap", "verify": "acme-oms"}), None),
            "role not implemented": (profile(connectors=[
                {"id": "acme-erp", "kind": "erp", "provider": "Acme ERP", "roles": ["read", "verify"], "credential_ref": "ACME_TOKEN"},
                *connectors[1:]], bindings={"read": "acme-erp", "write": "acme-zap", "verify": "acme-erp"}), None),
            "write without idempotency": (profile(connectors=connectors + [
                {"id": "raw", "kind": "unsafe", "provider": "Webhook", "roles": ["write"], "credential_ref": "ACME_TOKEN"}],
                bindings={"read": "acme-erp", "write": "raw", "verify": "acme-oms"}), None),
            "unknown capability": (profile(capabilities=["refunds.issue"]), None),
            "override for unoffered capability": (profile(capabilities=["products.search"],
                                                          capability_bindings={"returns.create": {"write": "acme-oms"}}), None),
            "unsupported currency": (profile(currency="EUR"), None),
            "demo connector outside mock": (profile(connectors=connectors + [
                {"id": "fixture", "kind": "demo", "provider": "demo", "roles": ["read"]}]), None),
            "malformed profile": ({"tenant_id": "acme"}, None),
        }
        factories = {**FACTORIES, "demo": Reader}
        for name, (value, credentials) in cases.items():
            with self.subTest(name), self.assertRaises(ConnectorConfigError):
                secrets = {"ACME_ZAP_TOKEN": "t", "ACME_TOKEN": "t"} if credentials is None else credentials
                ConnectorRegistry.from_profile(value, factories, credentials=secrets.get)

    def test_disabled_or_uncredentialed_connectors_fail_closed_for_that_company_only(self):
        connectors = [{**c, "enabled": False} if c["id"] == "acme-oms" else c for c in profile()["connectors"]]
        acme = build(profile(connectors=connectors)).tenant("acme")
        self.assertEqual(acme.status, {"acme-erp": "configured", "acme-zap": "configured", "acme-oms": "disabled"})
        self.assertFalse(acme.available("returns.create"))
        self.assertTrue(acme.available("orders.track"))
        with self.assertRaises(ConnectorUnavailable):
            acme.pin("returns.create")
        uncredentialed = build(profile(), {"ACME_TOKEN": "t"}).tenant("acme")
        self.assertEqual(uncredentialed.status["acme-zap"], "missing_credentials")
        with self.assertRaises(ConnectorUnavailable):
            uncredentialed.writer("returns.create")

    def test_profile_errors_do_not_echo_rejected_values(self):
        connectors = [{**profile()["connectors"][0], "settings": {"api_token": "s3cr3t-value"}}]
        with self.assertRaises(ConnectorConfigError) as caught:
            build(profile(connectors=connectors))
        self.assertNotIn("s3cr3t-value", str(caught.exception))

    def test_demo_connector_is_allowed_in_mock_environment(self):
        value = profile(environment="mock", capabilities=["products.search"],
                        connectors=[{"id": "fixture", "kind": "demo", "provider": "demo", "roles": ["read"]}],
                        bindings={"read": "fixture"})
        registry = ConnectorRegistry.from_profile(value, {"demo": Reader})
        self.assertEqual(registry.tenant("acme").descriptors["fixture"].environment, "mock")

    def test_descriptor_carries_guarantees_for_the_dispatcher(self):
        descriptor = build(profile()).tenant("acme").descriptors["acme-oms"]
        self.assertTrue(descriptor.guarantees.idempotent_by_key)
        self.assertTrue(descriptor.guarantees.lookup_by_key)
        self.assertIsNone(descriptor.guarantees.absence_authoritative_after_seconds)
        self.assertEqual(descriptor.roles, {Role.WRITE, Role.VERIFY})


if __name__ == "__main__":
    main()
