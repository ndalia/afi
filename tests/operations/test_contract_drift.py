"""The committed HTTP contract must match the application that serves it."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from gateway.app import create_app
from gateway.config import Settings

ROOT = Path(__file__).resolve().parents[2]


class ContractDriftTests(TestCase):
    def test_committed_openapi_matches_application(self):
        with TemporaryDirectory() as temp:
            generated = create_app(settings=Settings(db_path=str(Path(temp) / "schema.db"))).openapi()
        committed = json.loads((ROOT / "docs" / "openapi.json").read_text())
        self.assertEqual(committed, generated, "Run 'python scripts/export_openapi.py' and commit docs/openapi.json")
