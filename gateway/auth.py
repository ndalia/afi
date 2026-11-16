"""Local demo identities. Production OAuth/delegation is deliberately unsupported."""
from dataclasses import dataclass
from collections import defaultdict, deque
import threading
import time
from fastapi import HTTPException
from starlette.datastructures import Headers

from .identity import OperatorPermission


@dataclass(frozen=True)
class Principal:
    tenant_id: str
    principal_id: str
    role: str
    customer_id: str | None
    scopes: frozenset[str]
    permissions: frozenset[OperatorPermission] = frozenset()
    grant_id: str | None = None


AGENT_SCOPES = frozenset({"products.search", "orders.track", "returns.create"})
DEMO_PRINCIPALS = {
    "demo-agent-key": Principal("maison_demo", "agent_alice", "agent", "cus_alice", AGENT_SCOPES,
                                grant_id="grant_demo_alice"),
    "demo-operator-key": Principal("maison_demo", "operator_demo", "operator", None, frozenset(),
                                   frozenset(OperatorPermission)),
    "demo-viewer-key": Principal("maison_demo", "viewer_demo", "operator", None, frozenset(),
                                 frozenset({OperatorPermission.VIEWER})),
    "demo-reviewer-key": Principal("maison_demo", "reviewer_demo", "operator", None, frozenset(),
                                   frozenset({OperatorPermission.VIEWER, OperatorPermission.REVIEWER})),
    "demo-other-agent-key": Principal("other_demo", "agent_bob", "agent", "cus_bob", AGENT_SCOPES,
                                     grant_id="grant_demo_bob"),
}


def authenticate_demo(headers: Headers) -> Principal:
    """Use the same demo credential boundary for HTTP and optional MCP requests."""
    values = headers.getlist("authorization")
    scheme, _, token = values[0].partition(" ") if len(values) == 1 else ("", "", "")
    principal = DEMO_PRINCIPALS.get(token) if scheme.lower() == "bearer" else None
    if principal is None:
        raise HTTPException(401, detail={"code": "unauthorized", "message": "A valid demo credential is required"},
                            headers={"WWW-Authenticate": "Bearer"})
    return principal


class RateLimiter:
    """Bounded per-principal fixed sliding window; local single-process only."""
    def __init__(self, limit: int):
        if limit < 1:
            raise ValueError("Rate limit must be positive")
        self.limit = limit
        self._windows: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, principal: Principal) -> None:
        now = time.monotonic()
        key = (principal.tenant_id, principal.principal_id)
        with self._lock:
            window = self._windows[key]
            while window and window[0] <= now - 60:
                window.popleft()
            if len(window) >= self.limit:
                retry_after = max(1, int(60 - (now - window[0])) + 1)
                raise HTTPException(429, detail={"code": "rate_limited", "message": "Request rate exceeded"},
                                    headers={"Retry-After": str(retry_after)})
            window.append(now)
