"""Per-company configuration: which of a company's own systems serve each capability.

A company profile names the tenant, its environment, the capabilities it enables and
the connectors that reach its existing systems (an API, a Zapier or Pipedream hook, a
commerce platform). Bindings select the connector for each role:

- read: products, orders and evidence
- write: side effects
- verify: authoritative readback for reconciliation

Profiles carry credential *references* (an environment variable or secret-store name),
never secret values, and are never returned verbatim by the API.
"""
import json
import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Role = Literal["read", "write", "verify"]
CAPABILITY_IDS = ("products.search", "orders.track", "returns.create")
WRITE_CAPABILITIES = frozenset({"returns.create"})
SECRET_SETTING_HINTS = ("secret", "token", "password", "api_key", "apikey", "authorization", "credential")
IDENTIFIER = r"^[a-z0-9][a-z0-9_.-]{0,63}$"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ConnectorConfig(_Strict):
    id: str = Field(pattern=IDENTIFIER)
    kind: str = Field(pattern=IDENTIFIER, description="Connector factory, e.g. demo, http, shopify")
    provider: str = Field(min_length=1, max_length=80, description="Human label, e.g. Zapier, Shopify, Acme ERP")
    roles: tuple[Role, ...] = Field(min_length=1)
    settings: dict[str, str | int | bool] = Field(default_factory=dict)
    credential_ref: str | None = Field(default=None, pattern=r"^[A-Za-z_][A-Za-z0-9_./:-]{0,127}$")
    enabled: bool = True

    @field_validator("roles")
    @classmethod
    def unique_roles(cls, roles):
        if len(set(roles)) != len(roles):
            raise ValueError("roles must be unique")
        return roles

    @field_validator("settings")
    @classmethod
    def no_inline_secrets(cls, settings):
        for key in settings:
            if any(hint in key.lower().replace("-", "_") for hint in SECRET_SETTING_HINTS):
                raise ValueError(f"setting {key!r} looks like a secret; use credential_ref")
        return settings


class Bindings(_Strict):
    read: str
    write: str | None = None
    verify: str | None = None


class CompanyProfile(_Strict):
    tenant_id: str = Field(pattern=IDENTIFIER)
    display_name: str = Field(min_length=1, max_length=120)
    environment: Literal["mock", "sandbox", "live"]
    currency: Literal["USD"] = "USD"
    capabilities: tuple[Literal["products.search", "orders.track", "returns.create"], ...]
    connectors: tuple[ConnectorConfig, ...] = Field(min_length=1)
    bindings: Bindings

    @model_validator(mode="after")
    def consistent(self):
        if len(set(self.capabilities)) != len(self.capabilities):
            raise ValueError("capabilities must be unique")
        by_id = {c.id: c for c in self.connectors}
        if len(by_id) != len(self.connectors):
            raise ValueError("connector ids must be unique")
        writes = WRITE_CAPABILITIES & set(self.capabilities)
        for role in ("read", "write", "verify"):
            bound = getattr(self.bindings, role)
            if bound is None:
                if role != "read" and writes:
                    raise ValueError(f"{sorted(writes)} need a {role} binding")
                continue
            connector = by_id.get(bound)
            if connector is None:
                raise ValueError(f"{role} binding {bound!r} is not a configured connector")
            if role not in connector.roles:
                raise ValueError(f"connector {bound!r} does not declare the {role} role")
        demo = [c.id for c in self.connectors if c.kind == "demo"]
        if self.environment == "mock" and len(demo) != len(self.connectors):
            raise ValueError("mock profiles may only use demo connectors")
        if self.environment != "mock" and demo:
            raise ValueError(f"{self.environment} profiles cannot use demo connectors: {demo}")
        return self

    def connector(self, role: Role) -> ConnectorConfig | None:
        bound = getattr(self.bindings, role)
        return next((c for c in self.connectors if c.id == bound), None)

    def connector_status(self, connector: ConnectorConfig, environ=os.environ) -> str:
        if not connector.enabled:
            return "disabled"
        if connector.kind != "demo" and not (connector.credential_ref and connector.credential_ref in environ):
            return "missing_credentials"
        return "configured"

    def workspace(self, policy_version: int, environ=os.environ) -> dict:
        """The operator-facing view: no settings, URLs or credential references."""
        def served(connector):
            roles = [r for r in ("read", "write", "verify") if getattr(self.bindings, r) == connector.id]
            return [c for c in self.capabilities
                    if "read" in roles or (c in WRITE_CAPABILITIES and roles)]
        return {
            "tenant_id": self.tenant_id, "display_name": self.display_name,
            "environment": self.environment, "currency": self.currency,
            "policy_version": policy_version, "capabilities": list(self.capabilities),
            "connectors": [{"id": c.id, "kind": c.kind, "provider": c.provider, "roles": list(c.roles),
                            "capabilities": served(c), "status": self.connector_status(c, environ)}
                           for c in self.connectors],
        }


def _demo(tenant_id: str, name: str) -> CompanyProfile:
    return CompanyProfile(
        tenant_id=tenant_id, display_name=name, environment="mock", capabilities=CAPABILITY_IDS,
        connectors=(ConnectorConfig(id="demo_commerce", kind="demo", provider="Local demo commerce",
                                    roles=("read", "write", "verify")),),
        bindings=Bindings(read="demo_commerce", write="demo_commerce", verify="demo_commerce"))


DEMO_PROFILES = {p.tenant_id: p for p in (_demo("maison_demo", "Maison Demo"), _demo("other_demo", "Other Demo"))}


def load_profiles(path: str | None) -> dict[str, CompanyProfile]:
    """Load one profile per *.json file in a directory, or a single profile file.

    With no path, the local demo profiles are used.
    """
    if not path:
        return dict(DEMO_PROFILES)
    source = Path(path)
    files = sorted(source.glob("*.json")) if source.is_dir() else [source]
    if not files:
        raise ValueError(f"No company profiles found in {path}")
    profiles: dict[str, CompanyProfile] = {}
    for file in files:
        profile = CompanyProfile.model_validate(json.loads(file.read_text()))
        if profile.tenant_id in profiles:
            raise ValueError(f"Duplicate company profile for tenant {profile.tenant_id!r} in {file}")
        profiles[profile.tenant_id] = profile
    return profiles
