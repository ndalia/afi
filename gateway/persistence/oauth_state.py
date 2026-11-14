"""PostgreSQL `AuthorizationStateStore` (gateway.identity.oauth_state): consume is one DELETE ... RETURNING,
so concurrent callbacks with the same state cannot both receive it."""
from datetime import datetime

from psycopg_pool import ConnectionPool

from gateway.identity.oauth_state import AuthorizationState

FIELDS = ("tenant_id", "operator_session_id", "adapter_id", "connection_id", "expected_account_id", "expires_at")


class PostgresAuthorizationStateStore:
    def __init__(self, pool: ConnectionPool):
        self.pool = pool

    def put(self, digest: str, state: AuthorizationState) -> None:
        with self.pool.connection() as conn:
            conn.execute(f"INSERT INTO authorization_states (digest, {', '.join(FIELDS)}) VALUES (%s{', %s' * len(FIELDS)})",
                         (digest, *(getattr(state, name) for name in FIELDS)))

    def consume(self, digest: str) -> AuthorizationState | None:
        with self.pool.connection() as conn:
            row = conn.execute(f"DELETE FROM authorization_states WHERE digest = %s RETURNING {', '.join(FIELDS)}",
                               (digest,)).fetchone()
        return AuthorizationState(**row) if row else None

    def purge_expired(self, now: datetime) -> int:
        """Delete states that expired unused; returns how many."""
        with self.pool.connection() as conn:
            return conn.execute("DELETE FROM authorization_states WHERE expires_at <= %s", (now,)).rowcount
