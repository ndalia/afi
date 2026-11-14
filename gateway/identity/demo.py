"""Fixed local demo identities expressed as grants and contexts. Never usable in pilot mode."""
from datetime import datetime, timezone

from .context import AgentContext, OperatorContext, OperatorPermission
from .errors import invalid_token
from .grants import Grant, InMemoryGrantStore, check_grant

AGENT_SCOPES = frozenset({"products.search", "orders.track", "returns.create"})
ALL_OPERATOR_PERMISSIONS = frozenset(OperatorPermission)
_CONSENTED = datetime(2026, 1, 1, tzinfo=timezone.utc)
_EXPIRES = datetime(2100, 1, 1, tzinfo=timezone.utc)

DEMO_GRANTS = (
    Grant("grant_demo_alice", "maison_demo", "agent_alice", "cus_alice", AGENT_SCOPES, _CONSENTED, _EXPIRES),
    Grant("grant_demo_bob", "other_demo", "agent_bob", "cus_bob", AGENT_SCOPES, _CONSENTED, _EXPIRES),
)
_DEMO_AGENT_KEYS = {
    "demo-agent-key": ("maison_demo", "agent_alice", "cus_alice"),
    "demo-other-agent-key": ("other_demo", "agent_bob", "cus_bob"),
}
_DEMO_OPERATOR_KEYS = {
    "demo-operator-key": ("maison_demo", "operator_demo", ALL_OPERATOR_PERMISSIONS),
    "demo-viewer-key": ("maison_demo", "viewer_demo", frozenset({OperatorPermission.VIEWER})),
    "demo-reviewer-key": ("maison_demo", "reviewer_demo",
                          frozenset({OperatorPermission.VIEWER, OperatorPermission.REVIEWER})),
}


class DemoIdentity:
    """Maps the published demo keys to contexts backed by revocable in-memory grants."""

    def __init__(self, *, demo_mode: bool):
        if not demo_mode:
            raise RuntimeError("Demo identities are disabled outside local demo mode")
        self.grants = InMemoryGrantStore(DEMO_GRANTS)

    def authenticate(self, token: str) -> AgentContext | OperatorContext:
        if token in _DEMO_OPERATOR_KEYS:
            return OperatorContext(*_DEMO_OPERATOR_KEYS[token])
        if token not in _DEMO_AGENT_KEYS:
            raise invalid_token("unknown_demo_key")
        tenant_id, client_id, customer_id = _DEMO_AGENT_KEYS[token]
        grant = check_grant(self.grants.find(tenant_id, client_id, customer_id), tenant_id=tenant_id,
                            client_id=client_id, customer_id=customer_id, now=datetime.now(timezone.utc))
        return AgentContext(tenant_id, client_id, customer_id, grant.id, grant.scopes, grant.expires_at)
