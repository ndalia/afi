import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class WalkthroughTest(unittest.TestCase):
    def test_walkthrough_counts_effects_on_the_provider(self):
        spec = importlib.util.spec_from_file_location("connection_lab", ROOT / "scripts" / "connection_lab.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.json"
            self.assertEqual(module.main(["--out", str(out)]), 0)
            report = json.loads(out.read_text())
        self.assertEqual(report["provider_effects"], {"before_approval": 0, "after_execute": 1, "after_replay": 1})
        self.assertEqual([s["step"] for s in report["steps"]],
                         ["discover", "connect", "checks", "publish", "read", "preview", "approve_and_execute", "verify",
                          "replay", "report"])
        self.assertNotIn("fixture-maison-lab-token", json.dumps(report))


if __name__ == "__main__":
    unittest.main()
