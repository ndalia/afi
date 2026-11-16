"""Secret references for connections.

Bot 02 owns the production authorization/secret contract. Until it lands, a
connection may only name a credential the server provisioned for the caller's
tenant in a local fixture file (``GATEWAY_CONNECTION_FIXTURE_SECRETS``). Nothing
here reads arbitrary environment variables, and values never leave this module
except to the adapter that sends them.
"""
import json
from pathlib import Path
import re
from typing import Protocol

SECRET_REF = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")


class SecretResolver(Protocol):
    def resolve(self, tenant_id: str, ref: str) -> str | None: ...

    def values(self) -> list[str]: ...


class FixtureSecrets:
    def __init__(self, by_tenant: dict[str, dict[str, str]] | None = None):
        by_tenant = by_tenant or {}
        for tenant, refs in by_tenant.items():
            if not isinstance(refs, dict) or not all(
                    isinstance(k, str) and SECRET_REF.fullmatch(k) and isinstance(v, str) and v
                    for k, v in refs.items()):
                raise ValueError(f"Invalid fixture secrets for tenant {tenant!r}")
        self._by_tenant = {t: dict(r) for t, r in by_tenant.items()}

    @classmethod
    def from_file(cls, path: str | None) -> "FixtureSecrets":
        if not path:
            return cls()
        return cls(json.loads(Path(path).read_text()))

    def resolve(self, tenant_id: str, ref: str) -> str | None:
        return self._by_tenant.get(tenant_id, {}).get(ref)

    def values(self) -> list[str]:
        """Every secret value, so exports can prove none leaked."""
        return [v for refs in self._by_tenant.values() for v in refs.values()]
