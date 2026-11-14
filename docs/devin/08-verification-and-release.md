# Bot 08 — Independent safety verification and pilot release evidence

Independently verify the integrated product against the PRD. Follow `docs/devin/README.md`. Start with baseline tests now and expand as other bots deliver interfaces; report findings to 00 and the owning bot.

## Ownership

Own `tests/e2e/`, `tests/isolation/`, `tests/evaluation/`, `docs/acceptance-matrix.md`, and `docs/verification.md`. Existing unit-test files remain with implementation owners; propose targeted changes rather than editing their active work. Do not silently patch product code while independently assessing it.

## Work

- Map every starter/pilot requirement to implementation status, named test, evidence type, result, and remaining gate. Distinguish code review, unit mocks, independent fake HTTP, actual Postgres, provider sandbox, and real client evidence.
- Exercise cross-tenant/customer access through direct reads, cache, replay, lists, errors, events, approvals, and receipts. Check stale/revoked authority at execution time.
- Verify fee/currency constraints, missing input, altered/expired approvals, stale policies, conflicting decisions, concurrent duplicate submissions, and overlapping approvals.
- Run cross-process fault injection with 01/04 around every external-write boundary, including restart and temporarily unavailable evidence. Check effects at the independent provider, not only gateway HTTP statuses.
- Verify console behavior, install/package contents, current OpenAPI/examples, and operator runbooks. Add measured workload tests only with a published workload and explicit targets; do not claim fleet capacity from a tiny fixture.
- Prepare a release report with blockers, reproducible findings, and supported guarantees. Commercial validation, consent, operational staffing, and launch approval require human evidence.

## Acceptance

All defined isolation/retry/recovery cases pass, with no known unauthorized writes, private-data leaks, or duplicate effects in supported scenarios. A failed or unrun gate stays failed or unverified. The default local demo and a complete sandbox vertical slice are reproducible from the documentation.

Deliver the acceptance matrix and evidence report. The report recommends readiness; it does not authorize launch or promise zero real-world risk.
