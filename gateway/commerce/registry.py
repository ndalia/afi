"""Per-tenant binding of capabilities to company connectors.

A company profile names its connectors and which one serves each role (read,
write, verify), optionally per capability. One company can read from its ERP,
write through a Zapier/Pipedream hook and verify against its system of record.
Write and verify connector ids are pinned on each operation when it is
prepared, so reconciliation never switches provider mid-mutation.
"""
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
import hashlib
import json
import os
from typing import Any

from pydantic import ValidationError

from ..company import CAPABILITY_ROLES, CompanyProfile, ConnectorConfig
from .contract import CONTRACT_VERSION, ROLE_PROTOCOLS, CommerceReader, Guarantees, ReturnVerifier, ReturnWriter, Role


class ConnectorConfigError(ValueError):
    """A company profile cannot be bound safely; the gateway must not start with it."""


class ConnectorUnavailable(LookupError):
    """No usable connector is bound for this tenant, capability and role."""


@dataclass(frozen=True)
class ConnectorDescriptor:
    id: str
    kind: str
    provider: str
    roles: frozenset[str]
    environment: str
    guarantees: Guarantees
    fingerprint: str
    contract_version: str = CONTRACT_VERSION


def fingerprint(connector: ConnectorConfig) -> str:
    """Identifies what a connector id points at, so a repointed id is not mistaken for the original."""
    identity = connector.model_dump(mode="json", exclude={"id", "roles", "enabled"})
    if identity.get("mapping") is None:
        # Connectors without a mapping keep the fingerprints already pinned on their operations.
        identity.pop("mapping", None)
    return hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:32]


def _role(role: Role | str) -> str:
    return Role(role).value


Factory = Callable[[ConnectorConfig, str | None], Any]
CredentialLookup = Callable[[str], str | None]


@dataclass
class TenantConnectors:
    tenant_id: str
    environment: str
    currency: str
    capabilities: frozenset[str]
    descriptors: dict[str, ConnectorDescriptor]
    status: dict[str, str]
    _instances: dict[str, Any] = field(repr=False)
    _bindings: dict[tuple[str, str], str] = field(repr=False)

    @classmethod
    def from_profile(cls, profile: CompanyProfile | Mapping[str, Any], factories: Mapping[str, Factory], *,
                     credentials: CredentialLookup = os.environ.get) -> "TenantConnectors":
        """Bind a validated company profile. Static checks live in CompanyProfile; these are runtime ones.

        A disabled or uncredentialed connector is left unbound, so only that company's
        capabilities using it fail closed (ConnectorUnavailable).
        """
        if not isinstance(profile, CompanyProfile):
            try:
                profile = CompanyProfile.model_validate(profile)
            except ValidationError as exc:
                raise ConnectorConfigError(f"Invalid company profile: {exc.errors(include_url=False, include_input=False, include_context=False)}") from exc
        tenant = profile.tenant_id
        instances, descriptors, status = {}, {}, {}
        for connector in profile.connectors:
            if connector.kind not in factories:
                raise ConnectorConfigError(f"{tenant}: no factory for connector kind {connector.kind}")
            credential = credentials(connector.credential_ref) if connector.credential_ref else None
            if not connector.enabled:
                status[connector.id] = "disabled"
                continue
            if connector.needs_credential() and not credential:
                status[connector.id] = "missing_credentials"
                continue
            instance = factories[connector.kind](connector, credential)
            guarantees = getattr(instance, "guarantees", None)
            if not isinstance(guarantees, Guarantees):
                raise ConnectorConfigError(f"{tenant}: connector {connector.id} does not declare its guarantees")
            for role in connector.roles:
                if not isinstance(instance, ROLE_PROTOCOLS[role]):
                    raise ConnectorConfigError(f"{tenant}: connector {connector.id} does not implement the {role} role")
            instances[connector.id] = instance
            status[connector.id] = "configured"
            descriptors[connector.id] = ConnectorDescriptor(connector.id, connector.kind, connector.provider,
                                                            frozenset(connector.roles), profile.environment,
                                                            guarantees, fingerprint(connector))
        bindings = {}
        for capability in profile.capabilities:
            for role in CAPABILITY_ROLES[capability]:
                descriptor = descriptors.get(profile.binding(capability, role))
                if descriptor is not None:
                    cls._check_write_safety(tenant, capability, role, descriptor)
                    supports = getattr(instances[descriptor.id], "supports", None)
                    if supports is not None and not supports(capability):
                        raise ConnectorConfigError(f"{tenant}: connector {descriptor.id} does not map {capability}")
                    bindings[(capability, role)] = descriptor.id
        return cls(tenant, profile.environment, profile.currency, frozenset(profile.capabilities),
                   descriptors, status, instances, bindings)

    @staticmethod
    def _check_write_safety(tenant, capability, role, descriptor):
        # Without these guarantees an uncertain write cannot be reconciled, so writes stay disabled.
        if role == "write" and not descriptor.guarantees.idempotent_by_key:
            raise ConnectorConfigError(f"{tenant}: {descriptor.id} is not idempotent by operation key; "
                                       f"{capability} cannot write through it")
        if role == "verify" and not descriptor.guarantees.lookup_by_key:
            raise ConnectorConfigError(f"{tenant}: {descriptor.id} cannot look up by operation key; "
                                       f"{capability} cannot be verified through it")

    def binding(self, capability: str, role: Role | str) -> str:
        try:
            return self._bindings[(capability, _role(role))]
        except KeyError:
            raise ConnectorUnavailable(f"{self.tenant_id}: {capability} has no usable {_role(role)} connector") from None

    def available(self, capability: str) -> bool:
        return capability in self.capabilities and all(
            (capability, role) in self._bindings for role in CAPABILITY_ROLES[capability])

    def reader(self, capability: str) -> CommerceReader:
        return self._instances[self.binding(capability, "read")]

    def writer(self, capability: str) -> ReturnWriter:
        return self._instances[self.binding(capability, "write")]

    def verifier(self, capability: str) -> ReturnVerifier:
        return self._instances[self.binding(capability, "verify")]

    def pin(self, capability: str) -> dict[str, str]:
        """The connector identities to store on an operation before it is dispatched."""
        write, verify = self.binding(capability, "write"), self.binding(capability, "verify")
        return {"write": write, "verify": verify, "contract_version": CONTRACT_VERSION,
                "write_fingerprint": self.descriptors[write].fingerprint,
                "verify_fingerprint": self.descriptors[verify].fingerprint}

    def pinned_writer(self, pin: Mapping[str, str]) -> ReturnWriter:
        return self._pinned(pin, "write")

    def pinned_verifier(self, pin: Mapping[str, str]) -> ReturnVerifier:
        """The verifier recorded on the operation, never the tenant's current binding.

        Fails if the pinned id now points at a different kind, provider, settings or credential.
        """
        return self._pinned(pin, "verify")

    def _pinned(self, pin: Mapping[str, str], role: str):
        connector_id = pin.get(role)
        descriptor = self.descriptors.get(connector_id)
        if (pin.get("contract_version") != CONTRACT_VERSION or descriptor is None
                or role not in descriptor.roles or pin.get(f"{role}_fingerprint") != descriptor.fingerprint):
            raise ConnectorUnavailable(f"{self.tenant_id}: pinned {role} connector {connector_id} is unavailable")
        return self._instances[connector_id]


class ConnectorRegistry:
    def __init__(self, tenants: Mapping[str, TenantConnectors]):
        self._tenants = dict(tenants)

    @classmethod
    def from_profile(cls, profile: CompanyProfile | Mapping[str, Any], factories: Mapping[str, Factory], *,
                     credentials: CredentialLookup = os.environ.get) -> "ConnectorRegistry":
        return cls.from_profiles([profile], factories, credentials=credentials)

    @classmethod
    def from_profiles(cls, profiles, factories: Mapping[str, Factory], *,
                      credentials: CredentialLookup = os.environ.get) -> "ConnectorRegistry":
        tenants: dict[str, TenantConnectors] = {}
        for profile in profiles:
            bound = TenantConnectors.from_profile(profile, factories, credentials=credentials)
            if bound.tenant_id in tenants:
                raise ConnectorConfigError(f"Duplicate company profile for tenant {bound.tenant_id}")
            tenants[bound.tenant_id] = bound
        return cls(tenants)

    def tenant(self, tenant_id: str) -> TenantConnectors:
        try:
            return self._tenants[tenant_id]
        except KeyError:
            raise ConnectorUnavailable(f"No connectors are configured for tenant {tenant_id}") from None

    @property
    def tenant_ids(self) -> frozenset[str]:
        return frozenset(self._tenants)
