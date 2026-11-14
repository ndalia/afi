# Starter verification

Verified on November 13, 2026. This records the local reference implementation, not production readiness.

## Automated checks

The full suite passes **48 tests** using Python 3.14.6, FastAPI 0.141.1, Pydantic 2.13.4, Uvicorn 0.52.1, and httpx 0.28.1 in a new local virtual environment.

```bash
python -m unittest discover -s tests -v
```

Tests use isolated temporary SQLite databases and cover discovery, strict input validation, non-disclosing credential errors, agent/operator separation, tenant/customer isolation, authorization before cache and saved-result access, idempotent replay and conflicts, concurrent submissions and approvals, fee and return-policy constraints, approval expiry and digest binding, policy revision conflicts, delegation revocation, provider evidence validation, cache freshness, body limits, throttling, and non-demo startup refusal.

Recovery tests cover a committed write followed by timeout, reconstruction of the application before reconciliation, and timeout before a known provider result. Reconciliation never blindly repeats the mutation. Concurrent approvals create one operation and one mock return. Altering a persisted plan, input, or constraint invalidates its approval.

HTTP tests also reject duplicate authorization and idempotency headers and whitespace-only return reasons. Validation responses omit submitted values. Equivalent normalized defaults retain idempotency identity.

Playground script tests run `gateway/static/app.js` under Node (skipped when Node is not installed) and check that scenarios and capability changes keep the selected agent identity and fill in that identity's own order.

Python compilation and JavaScript syntax checks pass. The generated OpenAPI document is exported from the current application. The editable package installs successfully into a new virtual environment from the pinned dependencies.

## Local end-to-end checks

The server ran on loopback at port 8017 with a separate temporary database. The socket-based `scripts/demo.py` walkthrough completed discovery, search, order tracking, exact replay, approved return creation, timeout-after-commit reconciliation, and a return-window denial. It recorded five intents, four successes, one denial, and two mock writes; the ambiguous return was reconciled without another write.

The operator console was opened in the in-app browser. It loaded actual local counts and policy state. Interactive product search returned a timestamped result and read receipt; replay returned the same intent and receipt. Journey inspection showed the persisted event timeline. The missing-input scenario returned `order_id` and `reason` without a receipt or write, and the overview reflected the recorded work.

## Limits

The mock provider and gateway share SQLite. These checks do not establish reliability across independent production databases, network partitions, distributed workers, or real provider consistency models.

Docker/Compose, production deployment, load tests, live commerce, OAuth consent, external MCP/A2A clients, and refunds were not exercised. The dependency stack emits a Starlette TestClient deprecation warning; it does not fail the suite.

Production identity, real adapter verification, durable dispatch, shared limits, backups, and operational ownership remain pilot release gates. See `roadmap.md` and `architecture.md`.
