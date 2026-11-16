"""Connector overlay: published connections bound beside the company profile's connectors.

Engine, approvals, operations and reconciliation stay exactly as they are; they just ask
this registry for a tenant's connectors. For a capability a connection publishes:

* checks pass and the publication matches the connection revision -> bound to the connection;
* otherwise -> unbound, so the capability fails closed (no fallback to the profile or demo).

A connection that is connected keeps its connector registered even with nothing
servable, so operations pinned to it can still be verified. The credential reference in
the connector fingerprint embeds the verified account id: a different account behind the
same connection can never satisfy an existing operation's pin.
"""
import hashlib
import json
import threading
from typing import Callable

import httpx

from ..commerce.contract import CONTRACT_VERSION, CAPABILITY_ROLES
from ..commerce.http_connector import HttpCommerceConnector
from ..commerce.registry import (ConnectorConfigError, ConnectorDescriptor, ConnectorRegistry,
                                 ConnectorUnavailable, TenantConnectors, fingerprint)
from ..company import ConnectorConfig
from .service import ConnectionService


def connector_spec(doc: dict) -> ConnectorConfig:
    return ConnectorConfig(id=doc["id"], kind="http", provider=doc["provider"], roles=("read", "write", "verify"),
                           settings=dict(doc["settings"]),
                           credential_ref=f"conn.{doc['id']}.{account_ref(doc['account']['id'])}")


def account_ref(account_id: str) -> str:
    """A credential-reference-safe stand-in for the verified account, so a different account changes the pin."""
    return hashlib.sha256(account_id.encode()).hexdigest()[:32]


class ConnectionRegistry(ConnectorRegistry):
    def __init__(self, base: ConnectorRegistry, connections: ConnectionService,
                 transport_factory: Callable[[], httpx.BaseTransport] | None = None):
        super().__init__({t: base.tenant(t) for t in base.tenant_ids})
        self.base = base
        self.connections = connections
        self.transport_factory = transport_factory or connections.transport_factory
        self._cache: dict[str, tuple[str, TenantConnectors]] = {}
        self._instances: dict[tuple, HttpCommerceConnector] = {}
        self._lock = threading.Lock()
        # Set by the PostgreSQL engine store: records the versions runtime bindings pin (migration 0009).
        self.version_registrar: Callable[[str, list[dict]], None] | None = None

    def _base(self, tenant_id: str) -> TenantConnectors | None:
        try:
            return self.base.tenant(tenant_id)
        except ConnectorUnavailable:
            return None

    def _instance(self, spec: ConnectorConfig, secret: str) -> HttpCommerceConnector:
        key = (spec.id, fingerprint(spec), hash(secret))
        if key not in self._instances:
            # Drop this connection's retired clients; nothing new binds to them once settings change.
            for retired in [k for k in self._instances if k[0] == spec.id]:
                del self._instances[retired]
            self._instances[key] = HttpCommerceConnector(spec, secret, transport=self.transport_factory())
        return self._instances[key]

    def tenant(self, tenant_id: str) -> TenantConnectors:
        base = self._base(tenant_id)
        entries = self.connections.runtime(tenant_id)
        if not entries:
            if base is None:
                raise ConnectorUnavailable(f"No connectors are configured for tenant {tenant_id}")
            return base
        signature = json.dumps([[e["doc"]["id"], e["doc"]["revision"], e["doc"]["state"], sorted(e["published"]),
                                 sorted(e["servable"]), hash(e["secret"])] for e in entries])
        with self._lock:
            cached = self._cache.get(tenant_id)
            if cached and cached[0] == signature:
                bound = cached[1]
            else:
                bound = self._overlay(tenant_id, base, entries)
                self._cache[tenant_id] = (signature, bound)
        self._register_versions(tenant_id, bound, entries)
        return bound

    def _register_versions(self, tenant_id: str, bound: TenantConnectors, entries: list[dict]) -> None:
        """Register the version each runtime write binding pins before the engine can pin it on an operation.

        The pin holds connector ids and fingerprints only, so a change of connection state or health
        maps to the same immutable version.
        """
        if self.version_registrar is None:
            return
        runtime = {entry["doc"]["id"] for entry in entries}
        pins = [bound.pin(capability) for capability in sorted(bound.capabilities)
                if "write" in CAPABILITY_ROLES[capability] and bound.available(capability)
                and bound.binding(capability, "write") in runtime]
        if not pins:
            return
        try:
            self.version_registrar(tenant_id, pins)
        except Exception as exc:
            raise ConnectorUnavailable(f"{tenant_id}: runtime connector versions could not be registered") from exc

    def _overlay(self, tenant_id: str, base: TenantConnectors | None, entries: list[dict]) -> TenantConnectors:
        descriptors = dict(base.descriptors) if base else {}
        status = dict(base.status) if base else {}
        instances = dict(base._instances) if base else {}
        bindings = dict(base._bindings) if base else {}
        capabilities = set(base.capabilities) if base else set()
        for entry in entries:
            doc = entry["doc"]
            for capability in entry["published"]:
                capabilities.add(capability)
                for role in CAPABILITY_ROLES[capability]:
                    bindings.pop((capability, role), None)
            if entry["secret"] is None:
                status[doc["id"]] = doc["state"]
                continue
            spec = connector_spec(doc)
            try:
                instance = self._instance(spec, entry["secret"])
            except ConnectorConfigError:
                status[doc["id"]] = "invalid_settings"
                continue
            descriptor = ConnectorDescriptor(doc["id"], "http", doc["provider"], frozenset(spec.roles),
                                             doc["environment"], instance.guarantees, fingerprint(spec),
                                             CONTRACT_VERSION)
            descriptors[doc["id"]], instances[doc["id"]], status[doc["id"]] = descriptor, instance, "configured"
            for capability in entry["servable"]:
                for role in CAPABILITY_ROLES[capability]:
                    try:
                        TenantConnectors._check_write_safety(tenant_id, capability, role, descriptor)
                    except ConnectorConfigError:
                        continue
                    bindings[(capability, role)] = doc["id"]
        return TenantConnectors(tenant_id, base.environment if base else "sandbox", base.currency if base else "USD",
                                frozenset(capabilities), descriptors, status, instances, bindings)

    def enabled(self, tenant_id: str, profile_capabilities: frozenset[str]) -> frozenset[str]:
        """Profile capabilities, plus servable published ones, minus published ones that are not servable."""
        enabled = set(profile_capabilities)
        for entry in self.connections.runtime(tenant_id):
            enabled -= entry["published"] - entry["servable"]
            enabled |= entry["servable"]
        return frozenset(enabled)

    def bound_connection(self, tenant_id: str, capability: str) -> str | None:
        try:
            tenant = self.tenant(tenant_id)
            return tenant.binding(capability, CAPABILITY_ROLES[capability][0])
        except ConnectorUnavailable:
            return None

    @property
    def tenant_ids(self) -> frozenset[str]:
        return self.base.tenant_ids
