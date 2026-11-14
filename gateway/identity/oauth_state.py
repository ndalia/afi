"""Single-use OAuth authorization state for operator connection flows.

Provider-agnostic: this module performs no token exchange and holds no client credentials. The
operator's browser carries an opaque random state; the store keeps only its SHA-256 digest bound
to the tenant, operator session, adapter, connection, and (on reconnect) the expected provider
account. The durable store is owned by the ledger (bot 03).
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import secrets
from threading import Lock
from typing import Protocol

from .errors import IdentityError

MAX_STATE_TTL = timedelta(minutes=15)


@dataclass(frozen=True)
class AuthorizationState:
    tenant_id: str
    operator_session_id: str
    adapter_id: str
    connection_id: str
    expected_account_id: str | None
    expires_at: datetime


class AuthorizationStateStore(Protocol):
    def put(self, digest: str, state: AuthorizationState) -> None: ...

    def consume(self, digest: str) -> AuthorizationState | None:
        """Atomically delete and return the state, so at most one caller ever receives it."""
        ...


class InMemoryAuthorizationStateStore:
    """Test/demo store. Production uses a durable store with a single-statement delete-returning."""

    def __init__(self) -> None:
        self._states: dict[str, AuthorizationState] = {}
        self._lock = Lock()

    def put(self, digest: str, state: AuthorizationState) -> None:
        with self._lock:
            self._states[digest] = state

    def consume(self, digest: str) -> AuthorizationState | None:
        with self._lock:
            return self._states.pop(digest, None)


def _digest(state: str) -> str:
    return hashlib.sha256(state.encode()).hexdigest()


def _invalid(reason: str) -> IdentityError:
    return IdentityError(400, "invalid_state", "The authorization request is invalid or has expired", reason=reason)


def issue_state(store: AuthorizationStateStore, *, tenant_id: str, operator_session_id: str, adapter_id: str,
                connection_id: str, expected_account_id: str | None, now: datetime,
                ttl: timedelta = timedelta(minutes=10)) -> str:
    """Returns the opaque state to send to the provider. Only its digest is stored."""
    if not timedelta(0) < ttl <= MAX_STATE_TTL:
        raise ValueError("Authorization state TTL must be positive and at most 15 minutes")
    if not all((tenant_id, operator_session_id, adapter_id, connection_id)):
        raise ValueError("Authorization state must bind tenant, session, adapter and connection")
    state = secrets.token_urlsafe(32)
    store.put(_digest(state), AuthorizationState(tenant_id, operator_session_id, adapter_id, connection_id,
                                                 expected_account_id, now + ttl))
    return state


def consume_state(store: AuthorizationStateStore, state: str, *, tenant_id: str, operator_session_id: str,
                  adapter_id: str, now: datetime) -> AuthorizationState:
    """Validates a callback's state against the authenticated operator session and burns it.

    The state is consumed before any check, so a mismatched or expired attempt cannot be retried.
    The connection comes from the stored state, never from callback parameters.
    """
    if not isinstance(state, str) or not state:
        raise _invalid("missing")
    record = store.consume(_digest(state))
    if record is None:
        raise _invalid("unknown_or_replayed")
    if now >= record.expires_at:
        raise _invalid("expired")
    if (record.tenant_id, record.operator_session_id, record.adapter_id) != (tenant_id, operator_session_id, adapter_id):
        raise _invalid("binding_mismatch")
    return record


def require_expected_account(record: AuthorizationState, provider_account_id: str) -> None:
    """Called with the account the provider reports after the exchange. A reconnect must not switch accounts."""
    if not provider_account_id:
        raise IdentityError(409, "account_mismatch", "The provider did not report an account")
    if record.expected_account_id is not None and provider_account_id != record.expected_account_id:
        raise IdentityError(409, "account_mismatch",
                            "The authorized provider account does not match this connection")
