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
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .contract import (CAPABILITY_ROLES, CONTRACT_VERSION, ROLE_PROTOCOLS, CommerceReader,
                       Guarantees, ReturnVerifier, ReturnWriter, Role)

MOCK_ONLY_KINDS = frozenset({"demo"})
SUPPORTED_CURRENCIES = frozenset({"USD"})


class ConnectorConfigError(ValueError):
    """A company profile cannot be bound safely; the gateway must not start with it."""


class ConnectorUnavailable(LookupError):
    """No connector is bound for this tenant, capability and role."""


class _Spec(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class ConnectorSpec(_Spec):
    id: str = Field(min_length=1, max_length=80, pattern=r"^[a-zA-Z0-9_.-]+$")
    kind: str = Field(min_length=1)
    provider: str = Field(min_length=1)
    roles: frozenset[Role]
    settings: dict[str, Any] = Field(default_factory=dict)
    credential_ref: str | None = None


class ProfileView(_Spec):
    """The subset of a company profile the connector registry depends on."""
    tenant_id: str = Field(min_length=1)
    environment: Literal["mock", "sandbox", "live"]
    currency: str
    capabilities: list[str]
    connectors: list[ConnectorSpec]
    bindings: dict[Role, str] = Field(default_factory=dict)
    capability_bindings: dict[str, dict[Role, str]] = Field(default_factory=dict)


@dataclass(frozen=True)
class ConnectorDescriptor:
    id: str
    kind: str
    provider: str
    roles: frozenset[Role]
    environment: str
    guarantees: Guarantees
    fingerprint: str
    contract_version: str = CONTRACT_VERSION


def fingerprint(spec: ConnectorSpec) -> str:
    """Identifies what a connector id points at, so a repointed id is not mistaken for the original."""
    identity = spec.model_dump(mode="json", exclude={"id"})
    identity["roles"] = sorted(identity["roles"])
    return hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:32]


Factory = Callable[[ConnectorSpec, str | None], Any]
CredentialLookup = Callable[[str], str | None]


@dataclass
class TenantConnectors:
    tenant_id: str
    environment: str
    currency: str
    capabilities: frozenset[str]
    descriptors: dict[str, ConnectorDescriptor]
    _instances: dict[str, Any] = field(repr=False)
    _bindings: dict[tuple[str, Role], str] = field(repr=False)

    @classmethod
    def from_profile(cls, profile: Mapping[str, Any], factories: Mapping[str, Factory], *,
                     credentials: CredentialLookup = os.environ.get) -> "TenantConnectors":
        try:
            view = ProfileView.model_validate(profile)
        except ValidationError as exc:
            raise ConnectorConfigError(f"Invalid company profile: {exc.errors(include_url=False)}") from exc
        tenant = view.tenant_id
        if view.currency not in SUPPORTED_CURRENCIES:
            raise ConnectorConfigError(f"{tenant}: currency {view.currency} is not supported yet")
        instances, descriptors = {}, {}
        for spec in view.connectors:
            if spec.id in instances:
                raise ConnectorConfigError(f"{tenant}: duplicate connector id {spec.id}")
            if spec.kind not in factories:
                raise ConnectorConfigError(f"{tenant}: no factory for connector kind {spec.kind}")
            if spec.kind in MOCK_ONLY_KINDS and view.environment != "mock":
                raise ConnectorConfigError(f"{tenant}: {spec.kind} connectors are mock-only")
            credential = None
            if spec.credential_ref:
                credential = credentials(spec.credential_ref)
                if not credential:
                    raise ConnectorConfigError(f"{tenant}: credential {spec.credential_ref} for {spec.id} is not set")
            instance = factories[spec.kind](spec, credential)
            guarantees = getattr(instance, "guarantees", None)
            if not isinstance(guarantees, Guarantees):
                raise ConnectorConfigError(f"{tenant}: connector {spec.id} does not declare its guarantees")
            for role in spec.roles:
                if not isinstance(instance, ROLE_PROTOCOLS[role]):
                    raise ConnectorConfigError(f"{tenant}: connector {spec.id} does not implement the {role.value} role")
            instances[spec.id] = instance
            descriptors[spec.id] = ConnectorDescriptor(spec.id, spec.kind, spec.provider, spec.roles,
                                                       view.environment, guarantees, fingerprint(spec))
        bindings = {}
        for capability in view.capabilities:
            if capability not in CAPABILITY_ROLES:
                raise ConnectorConfigError(f"{tenant}: unknown capability {capability}")
            overrides = view.capability_bindings.get(capability, {})
            for role in CAPABILITY_ROLES[capability]:
                connector_id = overrides.get(role) or view.bindings.get(role)
                if not connector_id:
                    raise ConnectorConfigError(f"{tenant}: {capability} has no {role.value} connector")
                descriptor = descriptors.get(connector_id)
                if not descriptor or role not in descriptor.roles:
                    raise ConnectorConfigError(f"{tenant}: {connector_id} is not a {role.value} connector")
                cls._check_write_safety(tenant, capability, role, descriptor)
                bindings[(capability, role)] = connector_id
        unknown = set(view.capability_bindings) - set(view.capabilities)
        if unknown:
            raise ConnectorConfigError(f"{tenant}: bindings for capabilities not offered: {sorted(unknown)}")
        return cls(tenant, view.environment, view.currency, frozenset(view.capabilities),
                   descriptors, instances, bindings)

    @staticmethod
    def _check_write_safety(tenant, capability, role, descriptor):
        # Without these guarantees an uncertain write cannot be reconciled, so writes stay disabled.
        if role is Role.WRITE and not descriptor.guarantees.idempotent_by_key:
            raise ConnectorConfigError(f"{tenant}: {descriptor.id} is not idempotent by operation key; "
                                       f"{capability} cannot write through it")
        if role is Role.VERIFY and not descriptor.guarantees.lookup_by_key:
            raise ConnectorConfigError(f"{tenant}: {descriptor.id} cannot look up by operation key; "
                                       f"{capability} cannot be verified through it")

    def binding(self, capability: str, role: Role) -> str:
        try:
            return self._bindings[(capability, role)]
        except KeyError:
            raise ConnectorUnavailable(f"{self.tenant_id}: {capability} has no {role.value} connector") from None

    def reader(self, capability: str) -> CommerceReader:
        return self._instances[self.binding(capability, Role.READ)]

    def writer(self, capability: str) -> ReturnWriter:
        return self._instances[self.binding(capability, Role.WRITE)]

    def pin(self, capability: str) -> dict[str, str]:
        """The connector identities to store on an operation before it is dispatched."""
        write, verify = self.binding(capability, Role.WRITE), self.binding(capability, Role.VERIFY)
        return {"write": write, "verify": verify, "contract_version": CONTRACT_VERSION,
                "write_fingerprint": self.descriptors[write].fingerprint,
                "verify_fingerprint": self.descriptors[verify].fingerprint}

    def pinned_writer(self, pin: Mapping[str, str]) -> ReturnWriter:
        return self._pinned(pin, Role.WRITE)

    def pinned_verifier(self, pin: Mapping[str, str]) -> ReturnVerifier:
        """The verifier recorded on the operation, never the tenant's current binding.

        Fails if the pinned id now points at a different kind, provider, settings or credential.
        """
        return self._pinned(pin, Role.VERIFY)

    def _pinned(self, pin: Mapping[str, str], role: Role):
        connector_id = pin.get(role.value)
        descriptor = self.descriptors.get(connector_id)
        if (pin.get("contract_version") != CONTRACT_VERSION or descriptor is None
                or role not in descriptor.roles or pin.get(f"{role.value}_fingerprint") != descriptor.fingerprint):
            raise ConnectorUnavailable(f"{self.tenant_id}: pinned {role.value} connector {connector_id} is unavailable")
        return self._instances[connector_id]


class ConnectorRegistry:
    def __init__(self, tenants: Mapping[str, TenantConnectors]):
        self._tenants = dict(tenants)

    @classmethod
    def from_profile(cls, profile: Mapping[str, Any], factories: Mapping[str, Factory], *,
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
