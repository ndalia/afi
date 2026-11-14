"""Turn a bearer token into an agent or operator context, with no fallback between them."""
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone

from .context import AgentContext, OperatorContext, OperatorPermission
from .errors import IdentityError, invalid_token
from .grants import Grant, GrantStore, check_grant
from .tokens import SignatureVerifier, TokenPolicy, verify_bearer

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class AgentAuthenticator:
    """Validates agent access tokens and binds them to a current stored customer grant.

    The token's ``sub`` is the provider's customer identifier inside the token's tenant.
    Mapping that identifier to a commerce account is a separate trusted lookup.
    """

    def __init__(self, verifier: SignatureVerifier, policy: TokenPolicy, grants: GrantStore,
                 *, clock: Clock = utc_now):
        self.verifier, self.policy, self.grants, self.clock = verifier, policy, grants, clock

    def authenticate(self, token: str) -> AgentContext:
        now = self.clock()
        verified = verify_bearer(token, self.verifier, self.policy, now=now)
        grant = check_grant(self.grants.find(verified.tenant_id, verified.client_id, verified.subject),
                            tenant_id=verified.tenant_id, client_id=verified.client_id,
                            customer_id=verified.subject, now=now)
        return AgentContext(tenant_id=verified.tenant_id, client_id=verified.client_id,
                            customer_id=verified.subject, grant_id=grant.id,
                            scopes=verified.scopes & grant.scopes,
                            expires_at=min(verified.expires_at, grant.expires_at))

    def recheck(self, context: AgentContext, *, capability: str | None = None,
                resource: str | None = None) -> Grant:
        """Re-read the stored grant before protected results, replay, cache access, and execution."""
        now = self.clock()
        if context.expires_at is None or now >= context.expires_at + timedelta(seconds=self.policy.leeway_seconds):
            raise invalid_token("expired")
        grant = check_grant(self.grants.find(context.tenant_id, context.client_id, context.customer_id),
                            tenant_id=context.tenant_id, client_id=context.client_id,
                            customer_id=context.customer_id, now=now,
                            capability=capability, resource=resource)
        if grant.id != context.grant_id:
            raise IdentityError(403, "delegation_revoked", "The customer delegation was replaced")
        if capability is not None and capability not in context.scopes:
            raise IdentityError(403, "scope_required", "Credential does not authorize this capability")
        return grant


class OperatorAuthenticator:
    """Validates operator tokens issued for a distinct audience and maps provider roles to permissions."""

    def __init__(self, verifier: SignatureVerifier, policy: TokenPolicy,
                 role_permissions: Mapping[str, frozenset[OperatorPermission]], *,
                 role_claim: str = "roles", clock: Clock = utc_now):
        if not role_permissions:
            raise ValueError("Operator role mapping is required")
        self.verifier, self.policy, self.clock = verifier, policy, clock
        self.role_permissions, self.role_claim = dict(role_permissions), role_claim

    def authenticate(self, token: str) -> OperatorContext:
        verified = verify_bearer(token, self.verifier, self.policy, now=self.clock())
        roles = verified.claims.get(self.role_claim, [])
        if isinstance(roles, str):
            roles = roles.split()
        if not isinstance(roles, list) or not all(isinstance(role, str) for role in roles):
            raise invalid_token("invalid_roles")
        permissions = frozenset().union(*(self.role_permissions.get(role, frozenset()) for role in roles))
        if not permissions:
            raise IdentityError(403, "operator_required", "This credential has no operator permissions")
        return OperatorContext(tenant_id=verified.tenant_id, operator_id=verified.subject,
                               permissions=permissions, expires_at=verified.expires_at)


def require_distinct_audiences(agent: TokenPolicy, operator: TokenPolicy) -> None:
    """Agent and operator tokens must never be interchangeable."""
    if agent.audience == operator.audience:
        raise ValueError("Agent and operator tokens require different audiences")
