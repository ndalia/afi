"""Dependency-free JavaScript runner checks, independent of optional Playwright."""
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "Node.js is unavailable")
class WebsiteRunnerChecks(unittest.TestCase):
    def test_sequencing_failure_isolation_cache_and_cleanup(self):
        result = subprocess.run(
            [shutil.which("node"), str(Path(__file__).with_name("website_runner_checks.cjs"))],
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
