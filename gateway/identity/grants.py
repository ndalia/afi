"""Customer delegation grants: the server-side record of what a client may do for a customer."""
from dataclasses import dataclass, replace
from datetime import datetime
import threading
from typing import Protocol

from .errors import IdentityError


@dataclass(frozen=True)
class Grant:
    """Consent from one customer to one agent client inside one tenant.

    ``allowed_resources`` narrows the grant to specific resource references such as
    ``order:ord_1001``. ``None`` permits any resource the customer owns according to
    trusted business data; it never replaces that ownership check.
    """
    id: str
    tenant_id: str
    client_id: str
    customer_id: str
    scopes: frozenset[str]
    consented_at: datetime
    expires_at: datetime
    revoked_at: datetime | None = None
    allowed_resources: frozenset[str] | None = None

    def __post_init__(self):
        if not all((self.id, self.tenant_id, self.client_id, self.customer_id)):
            raise ValueError("Grant identifiers are required")
        if not isinstance(self.scopes, frozenset) or not (
                self.allowed_resources is None or isinstance(self.allowed_resources, frozenset)):
            raise TypeError("Grant scopes and resources must be frozensets")
        moments = [self.consented_at, self.expires_at] + ([self.revoked_at] if self.revoked_at else [])
        if any(moment.tzinfo is None for moment in moments):
            raise ValueError("Grant timestamps must be timezone-aware")
        if self.expires_at <= self.consented_at:
            raise ValueError("A grant must expire after consent")


def check_grant(grant: Grant | None, *, tenant_id: str, client_id: str, customer_id: str, now: datetime,
                capability: str | None = None, resource: str | None = None) -> Grant:
    """Return the grant when it authorizes the request at ``now``; raise otherwise."""
    if grant is None or (grant.tenant_id, grant.client_id, grant.customer_id) != (tenant_id, client_id, customer_id):
        raise IdentityError(403, "delegation_not_found", "No customer delegation authorizes this client")
    if grant.revoked_at is not None and grant.revoked_at <= now:
        raise IdentityError(403, "delegation_revoked", "The customer delegation was revoked")
    if now < grant.consented_at:
        raise IdentityError(403, "delegation_not_active", "The customer delegation is not active yet")
    if now >= grant.expires_at:
        raise IdentityError(403, "delegation_expired", "The customer delegation expired")
    if capability is not None and capability not in grant.scopes:
        raise IdentityError(403, "scope_required", "Credential does not authorize this capability")
    if resource is not None and grant.allowed_resources is not None and resource not in grant.allowed_resources:
        # Indistinguishable from a missing resource so grants do not disclose other resources.
        raise IdentityError(404, "not_found", "Resource not found")
    return grant


class GrantStore(Protocol):
    """Tenant-scoped grant lookup. Persistent implementations are owned by the ledger (bot 03)."""

    def find(self, tenant_id: str, client_id: str, customer_id: str) -> Grant | None: ...

    def get(self, tenant_id: str, grant_id: str) -> Grant | None: ...

    def revoke(self, tenant_id: str, grant_id: str, at: datetime) -> Grant | None:
        """Must lock the grant row exclusively (``FOR UPDATE``) so it serializes with dispatch,
        which holds the row ``FOR SHARE`` while marking an operation ``dispatching``."""
        ...


class InMemoryGrantStore:
    """Process-local store for the demo and tests; not durable and not shared across workers."""

    def __init__(self, grants: list[Grant] | tuple[Grant, ...] = ()):
        self._lock = threading.Lock()
        self._grants: dict[tuple[str, str, str], Grant] = {}
        for grant in grants:
            self.put(grant)

    def put(self, grant: Grant) -> None:
        with self._lock:
            self._grants[(grant.tenant_id, grant.client_id, grant.customer_id)] = grant

    def find(self, tenant_id: str, client_id: str, customer_id: str) -> Grant | None:
        with self._lock:
            return self._grants.get((tenant_id, client_id, customer_id))

    def get(self, tenant_id: str, grant_id: str) -> Grant | None:
        with self._lock:
            return next((grant for grant in self._grants.values()
                         if grant.tenant_id == tenant_id and grant.id == grant_id), None)

    def revoke(self, tenant_id: str, grant_id: str, at: datetime) -> Grant | None:
        with self._lock:
            for key, grant in self._grants.items():
                if grant.tenant_id == tenant_id and grant.id == grant_id:
                    if grant.revoked_at is None or grant.revoked_at > at:
                        grant = self._grants[key] = replace(grant, revoked_at=at)
                    return grant
        return None


@dataclass(frozen=True)
class GrantCheck:
    """Outcome of rechecking a stored grant outside an HTTP request (workers, reconciliation)."""
    allowed: bool
    code: str
    grant: Grant | None


def revalidate(store: GrantStore, tenant_id: str, grant_id: str, capability: str, now: datetime, *,
               resource: str | None = None) -> GrantCheck:
    """Recheck the grant recorded on an operation immediately before acting on it."""
    grant = store.get(tenant_id, grant_id)
    if grant is None:
        return GrantCheck(False, "delegation_not_found", None)
    try:
        check_grant(grant, tenant_id=tenant_id, client_id=grant.client_id, customer_id=grant.customer_id,
                    now=now, capability=capability, resource=resource)
    except IdentityError as exc:
        return GrantCheck(False, exc.code, grant)
    return GrantCheck(True, "allowed", grant)
