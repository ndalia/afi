from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

from tests.persistence.support import PostgresTestCase, psycopg, requires_postgres

if psycopg is not None:
    from gateway.persistence.migrate import MIGRATIONS_DIR, MigrationError, discover, migrate, status


@requires_postgres
class MigrationTest(PostgresTestCase):
    def test_up_down_up_on_empty_database(self):
        self.assertEqual(migrate(self.owner_url), len(discover()))
        self.assertTrue(all(done for *_, done in status(self.owner_url)))
        self.assertEqual(migrate(self.owner_url, target=0), 0)
        with self.owner() as conn:
            self.assertIsNone(conn.execute("SELECT to_regclass('operations')").fetchone()[0])
        migrate(self.owner_url)

    def test_upgrade_from_0001_enqueues_already_accepted_work(self):
        migrate(self.owner_url, target=1)
        with self.owner() as conn:
            conn.execute("""
                INSERT INTO tenants VALUES ('t', 't', 1);
                INSERT INTO policy_versions (tenant_id, version, document, published_by) VALUES ('t', 1, '{}', 's');
                INSERT INTO workflow_versions (ref, digest) VALUES ('w@1', 'd');
                INSERT INTO connector_versions (ref, digest) VALUES ('c@1', 'd');
                INSERT INTO intents (tenant_id, id, principal_id, idempotency_key, request_hash, capability, status,
                                     policy_version, document)
                  VALUES ('t', 'i1', 'p', 'k1', 'h', 'c', 'accepted', 1, '{}'),
                         ('t', 'i2', 'p', 'k2', 'h', 'c', 'accepted', 1, '{}');
                INSERT INTO operations (tenant_id, id, intent_id, operation_key, state, request, write_connector_id,
                                        verify_connector_id, workflow_version, connector_version)
                  VALUES ('t', 'o1', 'i1', 'ok1', 'prepared', '{}', 'c', 'c', 'w@1', 'c@1'),
                         ('t', 'o2', 'i2', 'ok2', 'unknown', '{}', 'c', 'c', 'w@1', 'c@1');""")
        migrate(self.owner_url)
        with self.owner() as conn:
            self.assertEqual(conn.execute("SELECT operation_id, kind FROM outbox ORDER BY operation_id").fetchall(),
                             [("o1", "dispatch"), ("o2", "verify")])

    def test_rollback_refuses_to_drop_accepted_work(self):
        self.test_upgrade_from_0001_enqueues_already_accepted_work()
        with self.assertRaisesRegex(psycopg.errors.RaiseException, "undispatched work"):
            migrate(self.owner_url, target=1)
        with self.owner() as conn:
            conn.execute("UPDATE outbox SET completed_at = now()")
        migrate(self.owner_url, target=1)
        with self.assertRaisesRegex(psycopg.errors.RaiseException, "intents exist"):
            migrate(self.owner_url, target=0)
        self.assertEqual([done for *_, done in status(self.owner_url)], [True] + [False] * (len(discover()) - 1))

    def test_edited_applied_migration_is_refused(self):
        migrate(self.owner_url)
        with self.owner() as conn:
            conn.execute("UPDATE schema_migrations SET checksum = 'edited' WHERE version = 1")
        with self.assertRaisesRegex(MigrationError, "edited after it was applied"):
            migrate(self.owner_url)

    def test_concurrent_runners_apply_once(self):
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(set(pool.map(lambda _: migrate(self.owner_url), range(4))), {len(discover())})
        self.assertTrue(MIGRATIONS_DIR.exists())


@unittest.skipIf(psycopg is None, "install the postgres extra")
class PackagedMigrationsTest(unittest.TestCase):
    def test_wheel_ships_the_migrations(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps", "-q", "-w", tmp, str(root)], check=True)
            wheel, = Path(tmp).glob("*.whl")
            with zipfile.ZipFile(wheel) as archive:
                archive.extractall(Path(tmp) / "site")
            packaged = discover(Path(tmp) / "site" / "gateway" / "persistence" / "migrations")
        self.assertEqual([(m.version, m.checksum, m.down_sql) for m in packaged],
                         [(m.version, m.checksum, m.down_sql) for m in discover()])
