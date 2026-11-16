# Connections and the test lab (bot 12, Slice A)

Status: **implemented for the local fixture provider only.** Sandbox and live environments are modelled but have no
adapter credentials, OAuth flow or production secret store. `gateway/app.py` resolves websites through bot 11's
tenant-scoped store (`InspectionWebsites(WebsiteService.lookup)`, `website-inspection/v1`). Every connection must
name a website registered in the operator's own tenant (`404 website_not_found` otherwise, including another
tenant's id). A connection with `source: discovery_proposal` is accepted only when the website's latest inspection
is `completed` with result `integration_candidate` and
has a `next_actions` entry `{action: connect_account, adapter_id}` for the chosen adapter
(`409 website_not_offering_adapter` otherwise). `source: operator_declared` still lets an operator choose an
implemented adapter for a registered website that the inspection did not propose.

## Model

A connection (`gateway/connections/`) is tenant-owned and bound to a website id, an adapter id/version
(`GET /v1/integrations`; only `http@1` is implemented) and an environment (`fixture`, `sandbox`, `live`).
Tenant and actor come from the operator credential, never the body. A connection stores a credential
**reference** (`secret_ref`); the server resolves it from `GATEWAY_CONNECTION_FIXTURE_SECRETS` (a local JSON file
`{tenant_id: {ref: value}}`). Values never appear in responses, events or reports.

Every change bumps `revision` and requires `expected_revision`. Capability publication pins the revision and the
verified provider account, so an account, URL or guarantee change takes the capability out of service until it is
re-checked and re-published. Lifecycle: `authorization_required → testing → connected | degraded |
reauthorization_required → disconnected`. Records, check runs, events and lab runs are kept after disconnect.

## Checks (non-mutating)

`POST /v1/connections/{id}/checks` runs configuration, reachability, authentication, schema, account match, scopes,
an authorized sample read (own order read, a different customer denied, product list) and verifier availability
(lookup of an unused operation key). The transport refuses every method except GET, and the check run records
the provider call count and methods. #46's refusal rules hold: fixture URLs must be loopback, non-loopback URLs must
be HTTPS, URLs carry no credentials, and writes stay `write_disabled` until the operator declares
`idempotent_writes` and `lookup_by_operation` and the verifier check passes. A passing check never publishes.

Readiness per capability: `unavailable`, `needs_scope`, `write_disabled`, `needs_mapping` (ready, not published) or
`enabled`, with a reason. `POST /v1/connections/{id}/capability-bindings` publishes or unpublishes one capability.

## Lab modes (one execution path)

`POST /v1/lab/runs` (Idempotency-Key required):

| mode | permission | what it does |
| --- | --- | --- |
| `inspect` | `lab_reader` | connection, readiness and last check |
| `read` | `lab_reader` | `Engine.create` for a read capability as the test customer's demo agent |
| `preview` | `lab_previewer` | `Engine.create` for a write; must end `pending_approval` (refused if policy would execute directly) |
| `execute` | `lab_executor` + `reviewer` | `Engine.approve` on the previewed intent with its exact `plan_hash`, then `Engine.get` |

**Owner decision (lab only):** one operator who holds both `lab_executor` and `reviewer` may approve and
execute their own preview; no second operator is required. A principal with `reviewer` alone (or `viewer`)
cannot execute. Locked in by `test_owner_decision_one_operator_may_preview_and_approve_own_execute`.

Execute refuses a stale preview (connection revision changed), a different plan hash, or a capability not bound
to this connection. Approval, operation persistence, connector pinning, reconciliation and replay are the
existing engine's. The lab only records the run; `gateway_verified_operations` comes from the gateway's
verified receipt, and provider-side effects are never inferred — count them on the provider.

Reports (`GET /v1/connections/{id}/report`, `GET /v1/lab/runs/{id}/report`) are redacted and mark cost and
provider-side counts `not_measured`.

## Walkthrough

```bash
python -m pip install -e .
python scripts/connection_lab.py          # or: make lab
```

It starts `gateway.connlab.fixture_provider` (the #19 fake provider plus `/v1/account` and token scopes, own
SQLite) and the gateway on free loopback ports, then runs connect → checks → publish → read → preview → approve
and execute → verify → replay → report. After each step it counts returns in the provider's admin ledger
(`GET /_admin/returns`) and writes the redacted report to `data/connection-lab-report.json`. Expected:
0 returns through preview, 1 after execute, still 1 after replay.
