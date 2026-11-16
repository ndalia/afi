"""Website lookup for connections, shaped to bot 11's ``website-inspection/v1`` record.

Bot 11 owns the tenant-scoped website record (``POST /v1/websites``). The gateway wires
``InspectionWebsites(WebsiteService.lookup)``, so a connection must name a website registered in
the same tenant. Its ``next_actions`` entries with ``action=connect_account`` name the adapters a
discovery-proposed connection may use. With no directory configured, no website exists.
"""
from dataclasses import dataclass
import re
from typing import Callable, Protocol

WEBSITE_ID = re.compile(r"^web_[A-Za-z0-9_-]{1,64}$")
SCHEMA_VERSION = "website-inspection/v1"


@dataclass(frozen=True)
class WebsiteRef:
    id: str
    tenant_id: str
    origin: str | None
    verified: bool
    source: str
    status: str | None = None
    inspection_id: str | None = None
    connect_adapters: tuple[str, ...] = ()

    def view(self) -> dict:
        return {"id": self.id, "origin": self.origin, "verified": self.verified, "source": self.source,
                "status": self.status, "inspection_id": self.inspection_id,
                "connect_adapters": list(self.connect_adapters)}


class WebsiteDirectory(Protocol):
    def get(self, tenant_id: str, website_id: str) -> WebsiteRef | None: ...


class NoWebsites:
    """Fail-closed default: no website is registered, so no connection can be created."""

    def get(self, tenant_id: str, website_id: str) -> WebsiteRef | None:
        return None


def from_inspection_record(tenant_id: str, record: dict) -> WebsiteRef:
    """Read the fields connections need from a ``website-inspection/v1`` WebsiteResponse."""
    if record.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"expected {SCHEMA_VERSION} website record")
    inspection = record.get("latest_inspection") or {}
    offered = inspection.get("state") == "completed" and inspection.get("result") == "integration_candidate"
    actions = (inspection.get("next_actions") or []) if offered else []
    adapters = tuple(dict.fromkeys(a["adapter_id"] for a in actions
                                   if a.get("action") == "connect_account" and a.get("adapter_id")))
    return WebsiteRef(record["id"], tenant_id, record.get("origin"), True, SCHEMA_VERSION,
                      record.get("status"), inspection.get("id"), adapters)


class InspectionWebsites:
    """Adapter over bot 11's website store: ``lookup(tenant_id, website_id)`` returns a record or None."""

    def __init__(self, lookup: Callable[[str, str], dict | None]):
        self._lookup = lookup

    def get(self, tenant_id: str, website_id: str) -> WebsiteRef | None:
        if not WEBSITE_ID.fullmatch(website_id):
            return None
        record = self._lookup(tenant_id, website_id)
        return None if record is None else from_inspection_record(tenant_id, record)


class StaticWebsites:
    """Server-side registered websites, per tenant. Used by tests."""

    def __init__(self, records: dict[tuple[str, str], str | None]):
        self._records = dict(records)

    def get(self, tenant_id: str, website_id: str) -> WebsiteRef | None:
        if (tenant_id, website_id) not in self._records:
            return None
        return WebsiteRef(website_id, tenant_id, self._records[(tenant_id, website_id)], True, "static_fixture")
