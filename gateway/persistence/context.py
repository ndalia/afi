from dataclasses import dataclass, field

ROLES = {"agent", "operator", "worker", "system"}


@dataclass(frozen=True)
class TenantContext:
    """Authenticated server-side authority for one ledger transaction. Never built from intent text."""

    tenant_id: str
    principal_id: str
    role: str
    customer_id: str | None = None
    grant_id: str | None = None
    client_id: str | None = None
    permissions: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self):
        if not self.tenant_id or not self.principal_id:
            raise ValueError("tenant_id and principal_id are required")
        if self.role not in ROLES:
            raise ValueError(f"unknown role {self.role!r}")
        if self.role == "agent" and not self.customer_id:
            raise ValueError("an agent context must carry the delegated customer")

    @classmethod
    def from_principal(cls, principal) -> "TenantContext":
        """Adapt an authenticated principal (demo `Principal` or an identity-provider context)."""
        permissions = getattr(principal, "permissions", None) or getattr(principal, "scopes", ()) or ()
        return cls(tenant_id=principal.tenant_id, principal_id=principal.principal_id, role=principal.role,
                   customer_id=getattr(principal, "customer_id", None), grant_id=getattr(principal, "grant_id", None),
                   client_id=getattr(principal, "client_id", None), permissions=frozenset(permissions))

    @classmethod
    def for_worker(cls, tenant_id: str, worker_id: str) -> "TenantContext":
        return cls(tenant_id=tenant_id, principal_id="worker:" + worker_id, role="worker")
