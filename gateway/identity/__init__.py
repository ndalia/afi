"""Provider-neutral identity and delegated-access contracts.

No identity provider is selected yet. See ``gateway/identity/README.md`` for the open
decisions, the grant schema requirements, and the operator session contract.
"""
from .authenticators import AgentAuthenticator, OperatorAuthenticator, require_distinct_audiences
from .context import AgentContext, OperatorContext, OperatorPermission
from .errors import IdentityError
from .grants import Grant, GrantCheck, GrantStore, InMemoryGrantStore, check_grant, revalidate
from .oauth_state import (AuthorizationState, AuthorizationStateStore, InMemoryAuthorizationStateStore,
                          consume_state, issue_state, require_expected_account)
from .tool_catalog import ToolSpec, visible_tools
from .tokens import SignatureVerifier, TokenPolicy, VerifiedToken, validate_claims, verify_bearer

__all__ = [
    "AgentAuthenticator", "AgentContext", "AuthorizationState", "AuthorizationStateStore", "Grant", "GrantCheck", "GrantStore", "IdentityError",
    "InMemoryAuthorizationStateStore", "InMemoryGrantStore", "OperatorAuthenticator", "OperatorContext", "OperatorPermission",
    "SignatureVerifier", "TokenPolicy", "ToolSpec", "VerifiedToken", "check_grant", "consume_state",
    "issue_state", "require_distinct_audiences", "require_expected_account", "revalidate", "validate_claims",
    "verify_bearer", "visible_tools",
]
