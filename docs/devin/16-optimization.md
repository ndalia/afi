# Bot 16 — Evidence-based optimization and controlled rollout

## Mission

Build a working feedback loop from journey evidence to evaluated, approved improvements. Implement the optimization pillar in `docs/company-agent-platform.md`; follow shared rules. You are not alone in the repo.

## Ownership

Own `gateway/optimization/`, `evals/optimization/`, `tests/optimization/`, and `docs/optimization.md`. Coordinate events/metrics with bot 07, evaluation independence with bot 08, knowledge/policies with bot 13, runtime/planner with bot 14/10, routes/cache with bot 15, reviewer permissions with bot 02, and screens with bot 06. Bot 00 coordinates shared contracts.

## Work packages

1. Compute trace-backed friction reports: repeated missing fields, unsupported outcomes, stale reads, expensive/redundant calls, manual-review reasons, route/provider failures, and unresolved-write age. Preserve eligibility and denial denominators.
2. Create a persisted proposal record: tenant, owner, evidence/window, affected capability/config versions, proposed change, expected benefit, safety impact, evaluation set/results, review state, rollout cohort, budget, rollback triggers, and publication audit.
3. Implement at least two concrete proposal types against fixtures: a capability-description/input-guidance improvement and a read TTL or equivalent read-route change. Draft policy clarification can be proposed but never auto-published.
4. Evaluate baseline versus candidate on versioned held-out cases. Shadow/replay must not dispatch mutations; use recorded outcomes/controlled fixtures. Keep current provider facts distinct from old trace snapshots.
5. Include adversarial/isolation/constraint/uncertainty regressions. Report quality, time, known cost, human touches, and safety effects, including unsuccessful work. Insufficient evidence produces no recommendation rather than a fabricated improvement.
6. Require authorized business review and expected config revision to publish. Scope rollout to an approved cohort, observe both business and safety metrics, and demonstrate rollback to a prior version.
7. Preserve pinned versions for accepted plans. Approval to test an optimization is not customer authorization, a spending-limit increase, or permission to change executable policy.
8. Expose proposals, evidence, review, and rollback results through agreed API/UI contracts. Redact traces; do not learn from another tenant's private content.

## Acceptance

Run a reproducible fixture dataset with repeated missing fields or redundant reads. Generate a specific proposal, show held-out comparison, reject a safety-regressing candidate, approve a valid candidate with the correct role, publish a versioned cohort, and trigger rollback in a controlled test.

Test unauthorized publication, stale reviewer version, cross-tenant evidence, altered evaluation artifacts, insufficient sample evidence, and attempted policy/permission expansion. Independent08 verifies metrics and no write replay. No unsupervised policy edits or success-rate gaming.

Deliver dataset provenance, evaluator commands, proposal lifecycle/API contracts, evidence/UI examples, and actual measured tradeoffs. Model-generated suggestions are optional; the evaluated approval/rollout loop must work without a paid model.
