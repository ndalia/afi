"""Cross-process fault injection around the external-write boundary.

A child process runs the gateway on a file database and is killed with os._exit at a write
boundary; a fresh gateway process-state then reopens the same database. Effects are counted at
the provider's own records, not inferred from gateway HTTP statuses.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import TestCase, expectedFailure, main
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.config import Settings
from gateway.connectors import DemoCommerce

CHILD = Path(__file__).with_name("_crash_child.py")
ALICE = {"Authorization": "Bearer demo-agent-key"}
OPERATOR = {"Authorization": "Bearer demo-operator-key"}


class CrashRecoveryTests(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db_path = str(Path(directory.name) / "gateway.sqlite3")

    def crash(self, mode, order_id="ord_1001"):
        child = subprocess.run([sys.executable, str(CHILD), self.db_path, mode, order_id],
                               capture_output=True, text=True, timeout=60)
        self.assertEqual(child.returncode, 0 if mode == "pending" else 70, child.stderr)
        return json.loads(child.stdout.splitlines()[0])

    def restart(self):
        self.app = create_app(settings=Settings(db_path=self.db_path))
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def provider_returns(self, order_id="ord_1001"):
        with self.app.state.store.tx() as conn:
            return conn.execute("SELECT COUNT(*) FROM returns WHERE tenant_id='maison_demo' AND order_id=?",
                                (order_id,)).fetchone()[0]

    def get(self, intent):
        return self.client.get(f"/v1/intents/{intent['id']}", headers=ALICE).json()

    def reconcile(self, intent):
        return self.client.post(f"/v1/intents/{intent['id']}/reconcile", headers=OPERATOR).json()

    def approve(self, intent):
        return self.client.post(f"/v1/intents/{intent['id']}/approval", headers=OPERATOR,
                                json={"decision": "approve", "plan_hash": intent["approval"]["plan_hash"]})

    def assert_repeat_approval_is_replay(self, intent, current):
        before = self.provider_returns()
        repeat = self.approve(intent)
        self.assertEqual(repeat.status_code, 200, repeat.text)
        self.assertEqual(repeat.json()["status"], current["status"])
        self.assertEqual(self.provider_returns(), before)

    def test_restart_between_plan_and_approval_executes_once(self):
        intent = self.crash("pending")
        self.restart()
        self.assertEqual(self.get(intent)["status"], "pending_approval")
        first = self.approve(intent).json()
        self.assertEqual(first["status"], "succeeded")
        self.assert_repeat_approval_is_replay(intent, first)
        self.assertEqual(self.provider_returns(), 1)

    def test_crash_after_provider_commit_is_unresolved_then_verified_without_second_write(self):
        intent = self.crash("after_write")
        self.restart()
        self.assertEqual(self.provider_returns(), 1)
        after_restart = self.get(intent)
        self.assertEqual(after_restart["status"], "verification_pending")
        self.assertIsNone(after_restart["receipt"])
        self.assert_repeat_approval_is_replay(intent, after_restart)
        reconciled = self.reconcile(intent)
        self.assertEqual(reconciled["status"], "succeeded")
        self.assertEqual(reconciled["receipt"]["verification"], "verified")
        self.assertEqual(self.reconcile(intent)["receipt"]["id"], reconciled["receipt"]["id"])
        self.assertEqual(self.provider_returns(), 1)

    def test_crash_before_provider_write_stays_unresolved_and_is_never_retried(self):
        intent = self.crash("before_write")
        self.restart()
        self.assertEqual(self.get(intent)["status"], "verification_pending")
        for _ in range(2):
            reconciled = self.reconcile(intent)
            self.assertEqual(reconciled["status"], "verification_pending")
            self.assertEqual(reconciled["error"]["code"], "verification_unavailable")
        self.assert_repeat_approval_is_replay(intent, reconciled)
        self.assertEqual(self.provider_returns(), 0)

    def test_evidence_temporarily_unavailable_after_restart_then_recovers(self):
        intent = self.crash("after_write")
        self.restart()
        with patch.object(DemoCommerce, "find_return", side_effect=ConnectionError("provider down")):
            unavailable = self.reconcile(intent)
        self.assertEqual(unavailable["status"], "verification_pending")
        self.assertEqual(unavailable["error"]["code"], "verification_unavailable")
        self.assertIsNone(unavailable["receipt"])
        self.assertEqual(self.reconcile(intent)["status"], "succeeded")
        self.assertEqual(self.provider_returns(), 1)

    @expectedFailure  # Finding F-01: a second write is executed while the first is unresolved.
    def test_new_request_for_order_with_unresolved_write_is_not_executed(self):
        # The first write's outcome is unknown, so a second write to the same order could duplicate it.
        self.crash("before_write")
        self.restart()
        second = self.client.post("/v1/intents", headers={**ALICE, "Idempotency-Key": str(uuid4())},
                                  json={"capability": "returns.create", "input": {"order_id": "ord_1001", "reason": "Wrong item"},
                                        "constraints": {"max_fee_cents": 0}}).json()
        if second["status"] == "pending_approval":
            self.approve(second)
        self.assertEqual(self.provider_returns(), 0)


if __name__ == "__main__":
    main()
