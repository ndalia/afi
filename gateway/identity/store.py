"""Durable login and session records; raw session IDs and agent keys are never stored.

Pre-authentication account/state/session lookups cannot select a tenant first.
They have no public list API. Client and delegation lookups are tenant scoped.
"""
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
import hmac
import json

from .grants import Grant


_AUTH_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS auth_accounts (
       issuer TEXT NOT NULL, subject TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('operator','customer')),
       tenant_id TEXT NOT NULL REFERENCES tenants(id), customer_id TEXT, permissions TEXT NOT NULL,
       active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)), PRIMARY KEY(issuer,subject,role),
       CHECK((role='customer' AND customer_id IS NOT NULL) OR (role='operator' AND customer_id IS NULL)))""",
    """CREATE TABLE IF NOT EXISTS auth_clients (
       tenant_id TEXT NOT NULL REFERENCES tenants(id), client_id TEXT NOT NULL, display_name TEXT NOT NULL,
       scopes TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)), PRIMARY KEY(tenant_id,client_id))""",
    """CREATE TABLE IF NOT EXISTS auth_login_states (
       state_hash TEXT PRIMARY KEY, role TEXT NOT NULL CHECK(role IN ('operator','customer')),
       verifier TEXT NOT NULL, nonce TEXT NOT NULL, binding_hash TEXT NOT NULL, expires_at BIGINT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS auth_sessions (
       sid_hash TEXT PRIMARY KEY, issuer TEXT NOT NULL, subject TEXT NOT NULL, role TEXT NOT NULL,
       csrf TEXT NOT NULL, created_at BIGINT NOT NULL, last_seen BIGINT NOT NULL, expires_at BIGINT NOT NULL,
       FOREIGN KEY(issuer,subject,role) REFERENCES auth_accounts(issuer,subject,role),
       CHECK(expires_at > created_at))""",
    "CREATE INDEX IF NOT EXISTS auth_login_states_expiry ON auth_login_states(expires_at)",
    "CREATE INDEX IF NOT EXISTS auth_sessions_expiry ON auth_sessions(expires_at)",
    """CREATE TABLE IF NOT EXISTS auth_delegation_tokens (
       token_hash TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id),
       grant_id TEXT NOT NULL, expires_at BIGINT NOT NULL)""",
)


class SQLIdentityStore:
    """Accepts a local SQLite Store or a psycopg ConnectionPool.

    PostgreSQL schema is installed only by migrations. SQLite tables are local
    demo/test conveniences and are never selected as a production fallback.
    """
    def __init__(self, database):
        self.database = database
        self.sqlite = hasattr(database, "conn") and hasattr(database, "tx")
        if self.sqlite:
            with database.tx() as conn:
                for statement in _AUTH_SCHEMA:
                    conn.execute(statement)

    @contextmanager
    def _cursor(self, tenant_id=None):
        if self.sqlite:
            with self.database.tx() as conn:
                yield conn
        else:
            from psycopg.rows import dict_row
            from gateway.persistence.operation_store import CURRENT_TX
            current = CURRENT_TX.get()
            if current is not None:
                if tenant_id is not None:
                    bound = current.cursor(row_factory=dict_row).execute(
                        "SELECT current_setting('app.tenant_id', true) AS tenant_id").fetchone()["tenant_id"]
                    if bound and bound != tenant_id:
                        raise ValueError("Identity lookup cannot change the active transaction tenant")
                    if not bound:
                        current.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
                yield current.cursor(row_factory=dict_row)
                return
            with self.database.connection() as conn, conn.transaction():
                if tenant_id is not None:
                    conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
                yield conn.cursor(row_factory=dict_row)

    def _execute(self, cursor, sql, params=()):
        return cursor.execute(sql if self.sqlite else sql.replace("?", "%s"), params)

    @staticmethod
    def _account(row):
        if row is None:
            return None
        result = dict(row)
        result["permissions"] = json.loads(result["permissions"])
        return result

    def put_account(self, issuer, subject, role, tenant_id, customer_id=None, permissions=()):
        if not issuer or not subject or not tenant_id or role not in {"operator", "customer"}:
            raise ValueError("An account requires issuer, subject, tenant and a supported role")
        if (role == "customer") != bool(customer_id):
            raise ValueError("Only customer accounts require a customer ID")
        with self._cursor(tenant_id) as cursor:
            # Mapping changes must require a new login, including permission additions.
            self._execute(cursor, "DELETE FROM auth_sessions WHERE issuer=? AND subject=? AND role=?",
                          (issuer, subject, role))
            self._execute(cursor, """INSERT INTO auth_accounts
                (issuer,subject,role,tenant_id,customer_id,permissions,active) VALUES(?,?,?,?,?,?,1)
                ON CONFLICT(issuer,subject,role) DO UPDATE SET tenant_id=excluded.tenant_id,
                customer_id=excluded.customer_id,permissions=excluded.permissions,active=1""",
                          (issuer, subject, role, tenant_id, customer_id, json.dumps(sorted(set(permissions)))))

    def account(self, issuer, subject, role):
        with self._cursor() as cursor:
            return self._account(self._execute(cursor, """SELECT * FROM auth_accounts
                WHERE issuer=? AND subject=? AND role=? AND active=1""", (issuer, subject, role)).fetchone())

    def disable_account(self, issuer, subject, role):
        with self._cursor() as cursor:
            self._execute(cursor, "UPDATE auth_accounts SET active=0 WHERE issuer=? AND subject=? AND role=?",
                          (issuer, subject, role))

    def customer_active(self, tenant_id, customer_id):
        with self._cursor(tenant_id) as cursor:
            return self._execute(cursor, """SELECT 1 FROM auth_accounts WHERE tenant_id=?
                AND customer_id=? AND role='customer' AND active=1 LIMIT 1""",
                                 (tenant_id, customer_id)).fetchone() is not None

    def put_client(self, tenant_id, client_id, display_name, scopes):
        if not tenant_id or not client_id or not display_name:
            raise ValueError("A client requires tenant, ID and display name")
        with self._cursor(tenant_id) as cursor:
            self._execute(cursor, """INSERT INTO auth_clients(tenant_id,client_id,display_name,scopes,active)
                VALUES(?,?,?,?,1) ON CONFLICT(tenant_id,client_id) DO UPDATE SET
                display_name=excluded.display_name,scopes=excluded.scopes,active=1""",
                          (tenant_id, client_id, display_name, json.dumps(sorted(set(scopes)))))

    def client(self, tenant_id, client_id):
        with self._cursor(tenant_id) as cursor:
            row = self._execute(cursor, "SELECT * FROM auth_clients WHERE tenant_id=? AND client_id=? AND active=1",
                                (tenant_id, client_id)).fetchone()
            if row is None:
                return None
            result = dict(row)
            result["scopes"] = json.loads(result["scopes"])
            return result

    def clients(self, tenant_id):
        with self._cursor(tenant_id) as cursor:
            rows = self._execute(cursor, """SELECT client_id,display_name,scopes FROM auth_clients
                WHERE tenant_id=? AND active=1 ORDER BY display_name,client_id""", (tenant_id,)).fetchall()
            return [{"client_id": row["client_id"], "display_name": row["display_name"],
                     "scopes": json.loads(row["scopes"])} for row in rows]

    def create_login(self, state_hash, role, verifier, nonce, binding_hash, expires_at):
        with self._cursor() as cursor:
            self._execute(cursor, """INSERT INTO auth_login_states
                (state_hash,role,verifier,nonce,binding_hash,expires_at) VALUES(?,?,?,?,?,?)""",
                          (state_hash, role, verifier, nonce, binding_hash, expires_at))

    def purge_expired_browser_state(self, now):
        with self._cursor() as cursor:
            self._execute(cursor, "DELETE FROM auth_login_states WHERE expires_at<=?", (now,))
            self._execute(cursor, "DELETE FROM auth_sessions WHERE expires_at<=?", (now,))

    def consume_login(self, state_hash, binding_hash, now):
        with self._cursor() as cursor:
            row = self._execute(cursor, "DELETE FROM auth_login_states WHERE state_hash=? RETURNING *",
                                (state_hash,)).fetchone()
            if (row is None or now >= row["expires_at"] or not isinstance(binding_hash, str)
                    or not hmac.compare_digest(row["binding_hash"], binding_hash)):
                return None
            return dict(row)

    def create_session(self, sid_hash, issuer, subject, role, csrf, now, expires_at):
        with self._cursor() as cursor:
            account = self._execute(cursor, "SELECT active FROM auth_accounts WHERE issuer=? AND subject=? AND role=?",
                                    (issuer, subject, role)).fetchone()
            if account is None or not account["active"]:
                raise ValueError("An active account is required for a session")
            self._execute(cursor, """INSERT INTO auth_sessions
                (sid_hash,issuer,subject,role,csrf,created_at,last_seen,expires_at) VALUES(?,?,?,?,?,?,?,?)""",
                          (sid_hash, issuer, subject, role, csrf, now, now, expires_at))

    def session(self, sid_hash, now, idle_seconds=900):
        if idle_seconds < 1:
            raise ValueError("Session idle timeout must be positive")
        with self._cursor() as cursor:
            lock = "" if self.sqlite else " FOR UPDATE OF s"
            row = self._execute(cursor, """SELECT a.*,s.csrf,s.created_at,s.last_seen,s.expires_at
                FROM auth_sessions s JOIN auth_accounts a ON a.issuer=s.issuer AND a.subject=s.subject AND a.role=s.role
                WHERE s.sid_hash=? AND a.active=1""" + lock, (sid_hash,)).fetchone()
            if row is None:
                return None
            if now >= row["expires_at"] or now >= row["last_seen"] + idle_seconds:
                self._execute(cursor, "DELETE FROM auth_sessions WHERE sid_hash=?", (sid_hash,))
                return None
            self._execute(cursor, "UPDATE auth_sessions SET last_seen=? WHERE sid_hash=?", (now, sid_hash))
            result = self._account(row)
            result["last_seen"] = now
            return result

    def revoke_session(self, sid_hash):
        with self._cursor() as cursor:
            self._execute(cursor, "DELETE FROM auth_sessions WHERE sid_hash=?", (sid_hash,))

    def put_delegation_token(self, token_hash, tenant_id, grant_id, expires_at):
        with self._cursor(tenant_id) as cursor:
            self._execute(cursor, """INSERT INTO auth_delegation_tokens
                (token_hash,tenant_id,grant_id,expires_at) VALUES(?,?,?,?)""",
                          (token_hash, tenant_id, grant_id, expires_at))

    def delegation_token(self, token_hash, now):
        with self._cursor() as cursor:
            row = self._execute(cursor, "SELECT * FROM auth_delegation_tokens WHERE token_hash=? AND expires_at>?",
                                (token_hash, now)).fetchone()
            return dict(row) if row is not None else None


class SQLiteGrantStore:
    """Durable grants for local identity tests, never a production substitute."""
    def __init__(self, store):
        self.store = store
        with store.tx() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS auth_grants (
                tenant_id TEXT NOT NULL REFERENCES tenants(id), id TEXT NOT NULL, client_id TEXT NOT NULL,
                customer_id TEXT NOT NULL, document TEXT NOT NULL, revoked_at TEXT,
                PRIMARY KEY(tenant_id,id))""")
            conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS auth_grants_active
                ON auth_grants(tenant_id,client_id,customer_id) WHERE revoked_at IS NULL""")
            conn.execute("""CREATE TRIGGER IF NOT EXISTS auth_grants_guard BEFORE UPDATE ON auth_grants
                WHEN NEW.tenant_id<>OLD.tenant_id OR NEW.id<>OLD.id OR NEW.client_id<>OLD.client_id
                OR NEW.customer_id<>OLD.customer_id
                OR json_remove(NEW.document,'$.revoked_at')<>json_remove(OLD.document,'$.revoked_at')
                OR json_extract(NEW.document,'$.revoked_at') IS NOT NEW.revoked_at
                OR (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS NOT OLD.revoked_at)
                BEGIN SELECT RAISE(ABORT,'Grants are immutable except for one revocation'); END""")
            conn.execute("""CREATE TRIGGER IF NOT EXISTS auth_grants_no_delete BEFORE DELETE ON auth_grants
                BEGIN SELECT RAISE(ABORT,'Grants cannot be deleted'); END""")

    @staticmethod
    def _grant(row):
        if row is None:
            return None
        data = json.loads(row["document"])
        data["scopes"] = frozenset(data["scopes"])
        data["allowed_resources"] = None if data["allowed_resources"] is None else frozenset(data["allowed_resources"])
        for name in ("consented_at", "expires_at", "revoked_at"):
            data[name] = datetime.fromisoformat(data[name]) if data[name] is not None else None
        return Grant(**data)

    @staticmethod
    def _document(grant):
        return json.dumps({"id": grant.id, "tenant_id": grant.tenant_id, "client_id": grant.client_id,
                           "customer_id": grant.customer_id, "scopes": sorted(grant.scopes),
                           "allowed_resources": None if grant.allowed_resources is None else sorted(grant.allowed_resources),
                           "consented_at": grant.consented_at.isoformat(), "expires_at": grant.expires_at.isoformat(),
                           "revoked_at": grant.revoked_at.isoformat() if grant.revoked_at else None}, sort_keys=True)

    def put(self, grant):
        with self.store.tx() as conn:
            conn.execute("INSERT INTO auth_grants(tenant_id,id,client_id,customer_id,document,revoked_at) VALUES(?,?,?,?,?,?)",
                         (grant.tenant_id, grant.id, grant.client_id, grant.customer_id, self._document(grant),
                          grant.revoked_at.isoformat() if grant.revoked_at else None))

    def find(self, tenant_id, client_id, customer_id):
        with self.store.tx() as conn:
            return self._grant(conn.execute("""SELECT document FROM auth_grants WHERE tenant_id=?
                AND client_id=? AND customer_id=? AND revoked_at IS NULL""", (tenant_id, client_id, customer_id)).fetchone())

    def get(self, tenant_id, grant_id):
        with self.store.tx() as conn:
            return self._grant(conn.execute("SELECT document FROM auth_grants WHERE tenant_id=? AND id=?",
                                            (tenant_id, grant_id)).fetchone())

    def revoke(self, tenant_id, grant_id, at):
        with self.store.tx() as conn:
            row = conn.execute("SELECT document FROM auth_grants WHERE tenant_id=? AND id=?", (tenant_id, grant_id)).fetchone()
            grant = self._grant(row)
            if grant is not None and grant.revoked_at is None:
                grant = replace(grant, revoked_at=at)
                conn.execute("UPDATE auth_grants SET document=?,revoked_at=? WHERE tenant_id=? AND id=?",
                             (self._document(grant), at.isoformat(), tenant_id, grant_id))
            return grant

    def list_for_customer(self, tenant_id, customer_id):
        with self.store.tx() as conn:
            return [self._grant(row) for row in conn.execute(
                "SELECT document FROM auth_grants WHERE tenant_id=? AND customer_id=? ORDER BY id",
                (tenant_id, customer_id)).fetchall()]
