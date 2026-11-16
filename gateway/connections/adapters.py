"""Implemented adapter definitions a connection may bind to.

Only adapters with code and tests behind them are ``available``. Planned paths are
listed so the console can say so honestly; they cannot be selected.
"""
from dataclasses import dataclass, field

HTTP_PROTOCOL = "gateway-connector-http/1"


@dataclass(frozen=True)
class CapabilityContract:
    capability: str
    read_only: bool
    required_scopes: frozenset[str]
    roles: tuple[str, ...]


@dataclass(frozen=True)
class AdapterDefinition:
    id: str
    version: str
    title: str
    available: bool
    auth_method: str
    protocol: str | None = None
    capabilities: tuple[CapabilityContract, ...] = ()
    verifier: str | None = None
    environments: tuple[str, ...] = ()
    note: str = ""
    settings_schema: dict = field(default_factory=dict)

    def capability(self, capability: str) -> CapabilityContract | None:
        return next((c for c in self.capabilities if c.capability == capability), None)

    def view(self) -> dict:
        return {"id": self.id, "version": self.version, "title": self.title, "available": self.available,
                "auth_method": self.auth_method, "protocol": self.protocol, "verifier": self.verifier,
                "environments": list(self.environments), "note": self.note,
                "settings_schema": self.settings_schema,
                "capabilities": [{"capability": c.capability, "read_only": c.read_only, "roles": list(c.roles),
                                  "required_scopes": sorted(c.required_scopes)} for c in self.capabilities]}


HTTP_V1 = AdapterDefinition(
    id="http", version="1", title="Gateway connector HTTP protocol v1", available=True,
    auth_method="secret_reference_bearer", protocol=HTTP_PROTOCOL,
    capabilities=(
        CapabilityContract("products.search", True, frozenset({"products:read"}), ("read",)),
        CapabilityContract("orders.track", True, frozenset({"orders:read"}), ("read",)),
        CapabilityContract("returns.create", False, frozenset({"orders:read", "returns:write"}),
                           ("read", "write", "verify")),
    ),
    verifier="find_return by server-issued operation key",
    environments=("fixture", "sandbox"),
    note="Account identity and scopes are read from GET /v1/account (proposed addition to the v1 protocol).",
    settings_schema={"base_url": "https URL (plain http only for loopback fixtures)", "timeout_ms": "int",
                     "idempotent_writes": "bool, operator-declared, default false",
                     "lookup_by_operation": "bool, operator-declared, default false"},
)

PLANNED = (
    AdapterDefinition("openapi-reviewed", "0", "Reviewed OpenAPI/REST mapping", False, "secret_reference_bearer",
                      note="Planned: proposals from bot 11's descriptor analysis; no executable mapping yet."),
    AdapterDefinition("mcp-tools", "0", "Selected tools from an existing MCP server", False, "protocol_defined",
                      note="Planned; not implemented."),
    AdapterDefinition("managed-workflow", "0", "Managed workflow (Zapier/Pipedream)", False, "secret_reference_bearer",
                      note="Planned; reach it today through the http adapter only if the workflow speaks protocol v1."),
)

ADAPTERS: dict[tuple[str, str], AdapterDefinition] = {(HTTP_V1.id, HTTP_V1.version): HTTP_V1}


def implemented(adapter: str, version: str) -> AdapterDefinition | None:
    return ADAPTERS.get((adapter, version))


def catalog() -> list[dict]:
    return [a.view() for a in (*ADAPTERS.values(), *PLANNED)]
