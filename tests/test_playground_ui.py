"""Runs the playground's browser-script tests under Node when it is installed."""
import shutil
import subprocess
from pathlib import Path
from unittest import TestCase, skipUnless

UI_TESTS = Path(__file__).parent / "ui"


@skipUnless(shutil.which("node"), "Node.js is required for the playground script tests")
class PlaygroundScriptTests(TestCase):
    def test_playground_script(self):
        result = subprocess.run(["node", "--test", *sorted(map(str, UI_TESTS.glob("*.test.mjs")))],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
