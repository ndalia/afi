"""A run proves independent provider effects and cleans up its own isolated database."""
import importlib.util
import json
from unittest import TestCase, skipUnless

from gateway.lab_scenarios import _case, run_scenarios
from tests.persistence.support import PostgresTestCase, requires_postgres


class ScenarioReportingTests(TestCase):
    def test_failure_is_streamed_as_failure_without_exception_details(self):
        updates, cases = [], []
        def broken():
            raise RuntimeError("secret=do-not-include")
        _case(cases, updates.append, "broken", "Broken service", broken)
        self.assertEqual([entry["status"] for entry in updates], ["running", "failed"])
        self.assertEqual(cases[0]["status"], "failed")
        self.assertNotIn("do-not-include", json.dumps(cases))


@requires_postgres
@skipUnless(all(importlib.util.find_spec(name) for name in ("authlib", "mcp", "httpx2")),
            "install the identity and MCP extras")
class ScenarioAcceptanceTests(PostgresTestCase):
    def test_all_scenarios_use_isolated_postgres_and_actual_http_merchant(self):
        updates = []
        report = run_scenarios(self.owner_url, self.app_url, updates.append)
        self.assertEqual(report["summary"]["failed"], 0, json.dumps(report["cases"], indent=2))
        self.assertEqual(report["summary"]["total"], 10)
        self.assertEqual(report["summary"]["passed"], 10)
        self.assertEqual(len(report["business"]["returns"]), 2)
        self.assertEqual(report["auth_mode"], "fixture_sessions_not_browser_oidc")
        self.assertTrue(all(case["duration_ms"] >= 0 for case in report["cases"]))
        self.assertNotIn("afi_agent_", json.dumps(report))
        self.assertEqual(report["metrics"]["provider_writes"], 2)
        self.assertGreaterEqual(report["metrics"]["cache_hits"], 1)
        with self.owner() as connection:
            self.assertFalse(connection.execute("SELECT 1 FROM pg_database WHERE datname=%s", (report["isolation_id"],)).fetchone())
        self.assertEqual(len(updates), 20)
