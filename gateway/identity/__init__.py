"""Provider-neutral identity and delegated-access contracts.

No identity provider is selected yet. See ``gateway/identity/README.md`` for the open
decisions, the grant schema requirements, and the operator session contract.
"""
from .authenticators import AgentAuthenticator, OperatorAuthenticator, require_distinct_audiences
from .context import AgentContext, OperatorContext, OperatorPermission
from .errors import IdentityError
from .grants import Grant, GrantCheck, GrantStore, InMemoryGrantStore, check_grant, revalidate
from .tokens import SignatureVerifier, TokenPolicy, VerifiedToken, validate_claims, verify_bearer

__all__ = [
    "AgentAuthenticator", "AgentContext", "Grant", "GrantCheck", "GrantStore", "IdentityError",
    "InMemoryGrantStore", "OperatorAuthenticator", "OperatorContext", "OperatorPermission",
    "SignatureVerifier", "TokenPolicy", "VerifiedToken", "check_grant", "require_distinct_audiences",
    "revalidate", "validate_claims", "verify_bearer",
]
