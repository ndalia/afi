"""PostgreSQL implementation of the identity `GrantStore` protocol (gateway/identity/grants.py). Reads are never cached, so a
revocation is visible to the next recheck."""
from datetime import datetime
from typing import TYPE_CHECKING

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

if TYPE_CHECKING:
    from gateway.identity.grants import Grant

_COLUMNS = "id, tenant_id, client_id, customer_id, scopes, allowed_resources, consented_at, expires_at, revoked_at"


def _grant(row: dict | None):
    from gateway.identity.grants import Grant

    if row is None:
        return None
    return Grant(id=row["id"], tenant_id=row["tenant_id"], client_id=row["client_id"], customer_id=row["customer_id"],
                 scopes=frozenset(row["scopes"]), consented_at=row["consented_at"], expires_at=row["expires_at"],
                 revoked_at=row["revoked_at"],
                 allowed_resources=None if row["allowed_resources"] is None else frozenset(row["allowed_resources"]))


class PostgresGrantStore:
    def __init__(self, pool: ConnectionPool):
        self.pool = pool

    def _query(self, tenant_id: str, sql: str, params: tuple) -> dict | None:
        from .operation_store import CURRENT_TX
        current = CURRENT_TX.get()
        if current is not None:
            current.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
            return current.cursor(row_factory=dict_row).execute(sql, params).fetchone()
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
            return conn.cursor(row_factory=dict_row).execute(sql, params).fetchone()

    def put(self, grant) -> None:
        """Record a newly consented grant; replaces nothing (a second active grant for the same client
        and customer is rejected by the database)."""
        self._query(grant.tenant_id,
                    f"INSERT INTO grants ({_COLUMNS}) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
                    (grant.id, grant.tenant_id, grant.client_id, grant.customer_id, sorted(grant.scopes),
                     None if grant.allowed_resources is None else sorted(grant.allowed_resources),
                     grant.consented_at, grant.expires_at, grant.revoked_at))

    def find(self, tenant_id: str, client_id: str, customer_id: str) -> "Grant | None":
        return _grant(self._query(tenant_id, f"SELECT {_COLUMNS} FROM grants WHERE tenant_id = %s AND client_id = %s "
                                             "AND customer_id = %s AND revoked_at IS NULL",
                                  (tenant_id, client_id, customer_id)))

    def get(self, tenant_id: str, grant_id: str) -> "Grant | None":
        return _grant(self._query(tenant_id, f"SELECT {_COLUMNS} FROM grants WHERE tenant_id = %s AND id = %s",
                                  (tenant_id, grant_id)))

    def list_for_customer(self, tenant_id: str, customer_id: str):
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
            rows = conn.cursor(row_factory=dict_row).execute(
                f"SELECT {_COLUMNS} FROM grants WHERE tenant_id=%s AND customer_id=%s ORDER BY consented_at DESC LIMIT 100",
                (tenant_id, customer_id)).fetchall()
            return [_grant(row) for row in rows]

    def revoke(self, tenant_id: str, grant_id: str, at: datetime) -> "Grant | None":
        """Set revoked_at once; an already revoked grant keeps its earlier revocation time. The row is
        locked FOR UPDATE, so it waits for (and then wins over) a dispatch holding it FOR SHARE."""
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(f"SELECT {_COLUMNS} FROM grants WHERE tenant_id = %s AND id = %s FOR UPDATE",
                              (tenant_id, grant_id)).fetchone()
            if row is not None and row["revoked_at"] is None:
                row = cur.execute(f"UPDATE grants SET revoked_at = %s, updated_at = now() "
                                  f"WHERE tenant_id = %s AND id = %s RETURNING {_COLUMNS}",
                                  (at, tenant_id, grant_id)).fetchone()
            return _grant(row)
