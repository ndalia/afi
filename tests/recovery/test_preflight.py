"""Dispatch preflight re-checks authority, approval binding, policy, and constraints."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest import TestCase, main

from gateway.workflows.preflight import DispatchFacts, disposition, violations

NOW = datetime(2026, 11, 13, tzinfo=timezone.utc)
READY = DispatchFacts(
    now=NOW, grant_active=True, grant_scopes=frozenset({"returns.create"}), capability="returns.create",
    writes_enabled=True, approval_required=True, approval_status="approved", approved_plan_hash="h1",
    current_plan_hash="h1", approval_expires_at=NOW + timedelta(minutes=5), pinned_policy_version=3,
    current_policy_version=3, eligibility_violation=None, fee_cents=0, max_fee_cents=0,
    pinned_versions=("returns.create/1", "demo-commerce/1"),
    supported_versions=frozenset({("returns.create/1", "demo-commerce/1")}))


class PreflightTests(TestCase):
    def test_current_facts_allow_dispatch(self):
        self.assertEqual(violations(READY), [])
        self.assertEqual(disposition([]), "dispatch")

    def test_each_stale_fact_blocks_dispatch(self):
        cases = {
            "delegation_revoked": dict(grant_active=False),
            "approval_mismatch": dict(current_plan_hash="h2"),
            "approval_expired": dict(approval_expires_at=NOW),
            "policy_changed": dict(current_policy_version=4),
            "return_window_closed": dict(eligibility_violation="return_window_closed"),
            "fee_constraint_exceeded": dict(fee_cents=500),
        }
        for code, change in cases.items():
            with self.subTest(code=code):
                found = violations(replace(READY, **change))
                self.assertEqual(found, [code])
                self.assertEqual(disposition(found), "abort")
        self.assertEqual(violations(replace(READY, grant_scopes=frozenset({"orders.track"}))), ["delegation_revoked"])
        self.assertEqual(violations(replace(READY, approval_status="pending")), ["approval_mismatch"])

    def test_kill_switch_and_unknown_versions_hold_without_aborting(self):
        for change, code in ((dict(writes_enabled=False), "writes_disabled"),
                             (dict(pinned_versions=("returns.create/2", "demo-commerce/1")), "version_unsupported")):
            found = violations(replace(READY, **change))
            self.assertEqual(found, [code])
            self.assertEqual(disposition(found), "hold")

    def test_hold_never_masks_an_abort(self):
        found = violations(replace(READY, writes_enabled=False, grant_active=False))
        self.assertEqual(disposition(found), "abort")

    def test_auto_approved_plans_skip_only_the_approval_check(self):
        auto = replace(READY, approval_required=False, approval_status=None, approved_plan_hash=None,
                       approval_expires_at=None)
        self.assertEqual(violations(auto), [])
        self.assertEqual(violations(replace(auto, current_policy_version=4)), ["policy_changed"])


if __name__ == "__main__":
    main()
