# Verification report

Recorded on 2026-11-13 against `main` at `94d17b4` with Python 3.12.16, FastAPI 0.141.1, Pydantic 2.13.4, Uvicorn 0.52.1 and httpx 0.28.1. This report covers the local reference implementation only. It is not evidence of production readiness. Requirement-by-requirement results are in [acceptance-matrix.md](acceptance-matrix.md).

## What was run

```bash
python -m pip install -e .
python -m unittest discover -s tests -v
python scripts/export_openapi.py && git diff --exit-code docs/openapi.json
```

| Tree | Tests | Result |
| --- | --- | --- |
| `main` (includes company profiles [#14](https://github.com/ndalia/afi/pull/14) and their verification [#17](https://github.com/ndalia/afi/pull/17), PostgreSQL ledger [#18](https://github.com/ndalia/afi/pull/18), order guard [#21](https://github.com/ndalia/afi/pull/21), HTTP connector [#19](https://github.com/ndalia/afi/pull/19)) | 168 | OK (skipped=26) |
| `main` + isolation [#5](https://github.com/ndalia/afi/pull/5) + crash recovery [#8](https://github.com/ndalia/afi/pull/8) + evaluation [#13](https://github.com/ndalia/afi/pull/13), merged locally | 201 | OK (skipped=26) |

The exported OpenAPI matched the committed `docs/openapi.json`. A fresh virtual environment installed the package with `gateway/static` (`app.js`, `index.html`, `styles.css`). The Starlette `TestClient` deprecation warning still appears and does not fail the run.

## Independent suites

Verification owns these suites, separate from implementation owners' unit tests. They use only the public HTTP API, plus a subprocess where a real process exit is needed. They assert effects at the demo provider's own table, not just at HTTP status codes.

- **Isolation** (`tests/isolation/`, 16 tests): cross-tenant and cross-customer direct reads, lists, metrics, policy, receipts, plans, events, approvals and reconciliation. Cache and replay after an order transfer, policy change, scope revocation or customer rebinding.
- **Crash recovery** (`tests/e2e/test_crash_recovery.py`, 5 tests): a child process is killed with `os._exit` at the pending, before-write and after-write boundaries, then a new process recovers on the same database. Committed writes are verified without a second write. Unknown writes stay unresolved and are never retried.
- **Evaluation** (`tests/evaluation/`, 12 tests): fee boundary and currency, missing input, altered, stale and expired approvals, conflicting and concurrent decisions, duplicate submissions and overlapping approvals.
- **Company profiles** (`tests/e2e/test_company_profiles.py`, 27 tests): fail-closed startup on unimplemented kinds, demo fallback and bad bindings. Inline-secret rejection without echo. `/v1/workspace` redaction and operator-only access. Disabled capabilities are hidden and refused, including after planning, while deny, approval replay and idempotent replay keep their recorded outcomes.

## Findings

| ID | Finding | Owner | Status |
| --- | --- | --- | --- |
| F-01 | After a crash leaves a write unresolved, a new request for the same order is planned, approved and written under a new key. Only the demo provider's one-return-per-order rule prevents a duplicate. | 01 (engine), reviewed by 04 | Fixed in #21 (`order_operation_unresolved`). Passing test in #8; it errored against the engine before #21 |
| F-02 | Secrets under unflagged or compound setting names, and URLs with embedded `user:pw@`, passed profile validation | 00 | Fixed in #14 |
| F-03 | A rejected inline secret value was printed in the startup error | 00 | Fixed in #14 |

## Limits of this evidence

- The demo provider shares the gateway's SQLite file, so its "independent" table does not prove behavior against a separate provider, network partitions or a real consistency model. Brief 01's fake provider is now on `main` (#19), but no verification suite drives it yet.
- The 26 skipped tests need a disposable PostgreSQL server (`GATEWAY_TEST_POSTGRES_DSN`), the identity contracts (02) or the `postgres` extra, so verification has not run the PostgreSQL ledger.
- Not run: the durable worker (04, #15), browser UI tests (06), a real MCP or HTTP agent client (09), website discovery and Connection Lab (11, 12), knowledge, runtime, routing and optimization (13 to 16), and any provider sandbox (05).
- No load or latency measurement was taken, so this report makes no performance or capacity claim.
- Runbooks are in review in #16 and were not checked against `main`.
- Still open for people to supply: merchant and provider account, delegated authorization and consent, the fee and currency model, operator staffing, commercial validation and launch approval.
