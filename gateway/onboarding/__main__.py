"""One command to try the onboarding prototype locally: python -m gateway.onboarding

Starts the fake commerce provider in its own process on a temporary SQLite file, seeds
one return created earlier under a known operation key (so verification has something
to find), then serves the onboarding page. Nothing outside this machine is called.
"""
import argparse
import os
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

import httpx
import uvicorn

from ..commerce.fake_provider import ProviderDB
from ..db import utcnow
from .app import create_onboarding_app

PROVIDER_TENANT = "maison_demo"
CREDENTIAL_REF = "FAKE_PROVIDER_TOKEN"
SEEDED_KEY = "op_onboarding_demo_1002"


def seed(db_path: str):
    db = ProviderDB(db_path)
    db.seed_demo_fixture()
    with db.tx() as conn:
        conn.execute("INSERT OR IGNORE INTO returns VALUES (?,?,?,?,?,?,?,?,?,?)", (
            "fret_onboarding_demo", PROVIDER_TENANT, SEEDED_KEY, "ord_1002", "cus_alice", "Too small", 0, "USD",
            "created", utcnow()))
    db.conn.close()


def wait_ready(url: str, admin_token: str, process: subprocess.Popen):
    deadline = time.monotonic() + 20
    while True:
        if process.poll() is not None:
            raise SystemExit(f"The fake provider exited with code {process.returncode}")
        try:
            httpx.get(f"{url}/_admin/returns", headers={"Authorization": f"Bearer {admin_token}"},
                      timeout=0.5).raise_for_status()
            return
        except httpx.HTTPError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.1)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8010, help="onboarding page port")
    parser.add_argument("--provider-port", type=int, default=8100,
                        help="fake provider port (examples/openapi/fake-provider.json names 8100)")
    args = parser.parse_args(argv)
    token, admin = secrets.token_urlsafe(16), secrets.token_urlsafe(16)
    provider_url = f"http://127.0.0.1:{args.provider_port}"
    with TemporaryDirectory(prefix="onboarding-") as tmp:
        db_path = f"{tmp}/provider.db"
        seed(db_path)
        process = subprocess.Popen(
            [sys.executable, "-m", "gateway.commerce.fake_provider", "--port", str(args.provider_port),
             "--db", db_path, "--tenant-token", f"{PROVIDER_TENANT}={token}", "--admin-token", admin])
        try:
            wait_ready(provider_url, admin, process)
            os.environ[CREDENTIAL_REF] = token
            print(f"Fake provider: {provider_url} (seeded return {SEEDED_KEY} for cus_alice / ord_1002)", flush=True)
            print(f"Onboarding prototype: http://127.0.0.1:{args.port}/", flush=True)
            app = create_onboarding_app(demo={"credential_ref": CREDENTIAL_REF, "operation_key": SEEDED_KEY,
                                              "provider_url": provider_url})
            uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
        finally:
            process.terminate()
            process.wait(10)


if __name__ == "__main__":
    main()
