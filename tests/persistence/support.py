"""Fresh PostgreSQL database per test case. Skipped unless GATEWAY_TEST_POSTGRES_DSN points at a
disposable superuser-accessible server (see compose.yaml here); the default suite stays database-free."""
import os
import unittest
import uuid

try:
    import psycopg
    from psycopg import conninfo, sql
except ImportError:  # optional `postgres` extra not installed
    psycopg = None

ADMIN_URL = os.getenv("GATEWAY_TEST_POSTGRES_DSN")
APP_ROLE, APP_PASSWORD = "afi_app_test", "afi_app_test"


def requires_postgres(cls):
    if not ADMIN_URL:
        return unittest.skip("set GATEWAY_TEST_POSTGRES_DSN to a disposable PostgreSQL server")(cls)
    if psycopg is None:
        raise RuntimeError("GATEWAY_TEST_POSTGRES_DSN is set but the postgres extra is not installed: "
                           "pip install -e '.[postgres]'")
    return cls


class PostgresTestCase(unittest.TestCase):
    """Creates an empty database; `owner_url` migrates and provisions, `app_url` is the RLS-bound role."""

    def setUp(self):
        self.db_name = "afi_test_" + uuid.uuid4().hex[:12]
        with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(self.db_name)))
            if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (APP_ROLE,)).fetchone():
                conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(APP_ROLE), sql.Literal(APP_PASSWORD)))
        self.owner_url = conninfo.make_conninfo(ADMIN_URL, dbname=self.db_name)
        self.app_url = conninfo.make_conninfo(ADMIN_URL, dbname=self.db_name, user=APP_ROLE, password=APP_PASSWORD)
        self.addCleanup(self._drop)

    def grant_app_role(self):
        with psycopg.connect(self.owner_url, autocommit=True) as conn:
            conn.execute(sql.SQL("GRANT afi_app TO {}").format(sql.Identifier(APP_ROLE)))

    def owner(self):
        return psycopg.connect(self.owner_url, autocommit=True)

    def _drop(self):
        with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(self.db_name)))
