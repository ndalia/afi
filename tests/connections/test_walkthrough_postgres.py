"""The connection lab walkthrough on a gateway running on PostgreSQL 16 (skipped without GATEWAY_TEST_POSTGRES_DSN)."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from persistence.support import PostgresTestCase, requires_postgres  # noqa: E402


def lab_module():
    spec = importlib.util.spec_from_file_location("connection_lab", ROOT / "scripts" / "connection_lab.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@requires_postgres
class PostgresWalkthroughTest(PostgresTestCase):
    def setUp(self):
        super().setUp()
        from gateway.persistence.migrate import migrate
        migrate(self.owner_url)
        self.grant_app_role()

    def test_walkthrough_on_postgres_counts_effects_on_the_provider(self):
        env = {"GATEWAY_DATABASE_URL": self.app_url, "GATEWAY_MIGRATION_DATABASE_URL": self.owner_url}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, env):
            out = Path(tmp) / "report.json"
            self.assertEqual(lab_module().main(["--out", str(out)]), 0)
            report = json.loads(out.read_text())
        self.assertEqual(report["result"], "pass")
        self.assertEqual(report["provider_effects"], {"before_approval": 0, "after_execute": 1, "after_replay": 1})


if __name__ == "__main__":
    unittest.main()
