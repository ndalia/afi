#!/usr/bin/env python3
"""Export the exact FastAPI HTTP contract using an isolated temporary DB."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gateway.app import create_app

with TemporaryDirectory() as temp:
    app = create_app(db_path=str(Path(temp) / "schema.db"))
    destination = Path(__file__).resolve().parents[1] / "docs" / "openapi.json"
    destination.write_text(json.dumps(app.openapi(), indent=2) + "\n")
    print(destination)
