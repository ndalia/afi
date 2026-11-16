# PostgreSQL ledger migrations

Production persistence for the gateway. The default local demo still uses SQLite (`gateway/db.py`) and needs no database service. **SQLite demo data is demo-only:** nothing migrates or reinterprets it as PostgreSQL ledger records, and a later import would need its own reviewed design.

The engine uses this ledger when `GATEWAY_DATABASE_URL` is set (`gateway/persistence/engine_store.py`); otherwise it stays on SQLite. In that mode the request path only prepares an operation with its outbox row, and the in-process `Worker` (`gateway/workers/loop.py`) is the only dispatcher. Demo connectors still read and write the SQLite fixture.

## Running

```bash
python -m pip install -e '.[postgres]'
export GATEWAY_MIGRATION_DATABASE_URL=postgresql://owner@host/afi   # migration/owner role, not the app role
python -m gateway.persistence.migrate status
python -m gateway.persistence.migrate up
python -m gateway.persistence.migrate down --target 1             # explicit target required
```

Each migration runs in its own transaction while holding an advisory lock, so concurrent deploy jobs apply it exactly once. `schema_migrations` stores a SHA-256 checksum for every applied file. The runner refuses to start when an applied file was edited, or when the database contains a version this code does not know (for example, after a code rollback). Change the schema by adding a new numbered pair `NNNN_name.up.sql` and `NNNN_name.down.sql`. Never edit an applied migration.

## Demo grants for sandbox companies

Startup seeds the fixed demo customer grants (`grant_demo_alice`, `grant_demo_bob`) for **mock** companies only. A **sandbox** demo company gets none by default, so the demo agent's approved writes are refused at dispatch with `delegation_revoked` and nothing reaches the provider. To give it its demo customers' grants, run the explicit provisioning command with the owner role (owner decision D-2):

```bash
export GATEWAY_MIGRATION_DATABASE_URL=postgresql://owner@host/afi   # owner role, as for migrations
export GATEWAY_COMPANY_CONFIG=config/companies                     # the profiles the gateway runs with
python scripts/provision_demo_grants.py --tenant maison_demo --actor "$USER"
make provision-demo-grants TENANT=maison_demo                      # same, actor defaults to the OS user
```

- The tenant must already be in the ledger. Start the gateway once with `GATEWAY_MIGRATION_DATABASE_URL` set so it provisions the tenant and pinned versions.
- The command refuses `live` companies and tenants with no demo customers (exit 3 or 2). It writes nothing in those cases.
- It is idempotent. A rerun creates no duplicate and reports the existing grant under `already_present`.
- It refuses, and writes nothing, when a demo grant was revoked or another active grant already covers the same agent and customer. A run in that state could not make the demo agent's writes succeed.
- Every run appends one `demo_grants.provisioned` row to `provisioning_events` (`0007`). The row records the actor, the time, the tenant and which grants were created. The table is append-only, and the application role can only read it under row-level security. Rolling `0007` back is refused while the table holds any event.
- The output is a JSON summary of grant ids and the audit event id. It never includes the database URL or a credential.
- The grants use the demo's labelled ids (`grant_demo_*`) and are tied to the demo agent keys, so they are fixtures, not real customer consent. Revoke them like any other grant. The SQLite demo needs no provisioning: it uses the built-in demo grants.

## Runtime connector versions (`0009`)

Connections published at runtime (`gateway/connections`) bind connectors that no company profile declares, so startup provisioning cannot register their versions. When the connector overlay binds a published write capability, `ConnectionRegistry` registers the exact pin (connector ids, contract version, fingerprints) through `PostgresEngineStore.register_runtime_versions`, before the engine can pin it on an operation:

- Row: `connector_versions (ref, digest, source = 'runtime', tenant_id, pin)`, with `ref = 'pin:' || digest`. Provisioned rows keep `source = 'provisioned'`.
- The application role may only insert `runtime` rows for the tenant its transaction is bound to (row-level security). It cannot update or delete any row, and `connector_versions_immutable` refuses updates from every role.
- The pin holds no connection state, so a connection that degrades, recovers or is re-checked maps to the same version, and an accepted operation's `connector_version` never changes. A different account or settings change the fingerprint, which is a new version that needs a new publish.
- If registration fails, the tenant's connectors are unavailable (fail closed), so nothing is written without a registered version.
- Rolling `0009` back is refused while any runtime version exists.

## Company-agent requests and intake decisions (`0010`, `0011`)

In PostgreSQL mode the company-agent runtime keeps its requests in `agent_requests` and its continuation keys in `agent_continuations` (`gateway/agent/postgres.py`), and planner decision records go to `intake_decisions` (`PostgresDecisionLog`). All three are tenant-scoped under row-level security. Request identity columns are immutable, continuation and decision rows are append-only, and nothing is deleted. Changes to one request are serialized across processes with `pg_advisory_xact_lock` on a connection from a separate small pool. Rolling back either migration is refused while its tables hold rows.

## Connection records (`0012`)

In PostgreSQL mode connection records, their check runs and audit events, and connection-lab runs are in `connection_records`, `connection_check_runs`, `connection_events` and `lab_runs` (`gateway/connections/postgres.py`), all under tenant row-level security. Check runs, events and lab runs are append-only, and connections are never deleted (disconnect is a state). Writes for one tenant are serialized with `pg_advisory_xact_lock`, as the SQLite store's lock does, so a revision check, a single-binding publish and a lab idempotency check each see committed state. The store has its own small pool, because the connector overlay reads connections while an engine transaction may hold an engine-pool connection. Rolling back is refused while connections exist.

## Privileges and tenant isolation

- The migration/owner role owns every table. It provisions tenants and registers workflow/connector versions through `gateway/persistence/admin.py`. The application never connects as this role, because table owners bypass row-level security.
- `afi_app` is a `NOLOGIN` role created by `0001`. Grant it to the application's login role with `GRANT afi_app TO <login>`. It holds only these privileges: `SELECT`/`INSERT` on append-only tables (events, plans, policy versions, evidence), `SELECT`/`INSERT`/`UPDATE` on mutable state, `UPDATE (policy_version)` on tenants, and `UPDATE (revoked_at, updated_at)` on grants. Its only `DELETE` privileges are on `authorization_states`, where deleting a single-use OAuth state is how it is consumed (`PostgresAuthorizationStateStore.consume` is one `DELETE ... RETURNING`), and on the disposable, tenant-scoped `read_cache` (`0004`). That table has no row-level security: the callback consumes by digest before it knows the tenant, and `consume_state` then checks the bound tenant, session and adapter.
- Every tenant table has a row-level security policy on `tenant_id = current_setting('app.tenant_id', true)`. `Ledger` sets the value with `set_config(..., true)`, which scopes it to the current transaction, from an authenticated `TenantContext` and never from intent text. With no setting, the role sees no rows.
- The `outbox` table has no row-level security. It holds only identifiers and scheduling state, so cross-tenant workers can claim from it. Each claimed operation is then read and updated under its own tenant setting.
- Triggers keep these rows immutable even for the owner: policy versions, plans, events, version registries, and evidence. On operations, the identity and request cannot change, and rows in a terminal state (`verified`, `failed`, `aborted`) cannot change at all. A grant can only be revoked, and only once.

## Pooling

`create_pool()` opens autocommit connections. Each ledger call runs in one explicit transaction. When a connection returns to the pool, the pool runs `DISCARD ALL`, which clears settings, temporary tables, and advisory locks. Server-side prepared statements are disabled, so neither the reset nor a transaction-mode PgBouncer can orphan one.

## Outbox and claims (contract with durable execution)

- `prepare_operation` writes the operation and a `dispatch` outbox row in one transaction, before any external write. The operation copies the plan's pinned `workflow_version`/`connector_version`.
- `claim_outbox(worker_id, kind, lease_seconds, limit)` uses `FOR UPDATE SKIP LOCKED`. Each claim increments the operation's monotonic `lease_token` fencing token. Releasing a lease keeps the token, so no token is ever reused.
- `transition_operation` locks the operation row before writing. On `prepared -> dispatching` it re-checks the grant `FOR SHARE` and runs the caller's `guard(row)` in the same transaction. A failure raises `PreconditionFailed` and writes nothing. `PostgresGrantStore.revoke` takes the grant `FOR UPDATE`, so a revoke that commits first always blocks the dispatch.
- `transition_operation(ctx, op_id, expected_state, to_state, lease_token=None, **fields)` is a compare-and-set. It returns `False` when the state or the unexpired lease token no longer matches.
- Moving to `awaiting_verification` or `unknown` closes the dispatch row and queues a `verify` row. An uncertain write is therefore verified, never re-dispatched.
- Terminal and `escalated` states close the outbox and release the lease.
- `schedule(ctx, op_id, next_attempt_at)` releases the lease and defers the open rows.

## Upgrade and rollback limits

- `0002` backfills outbox rows for operations already accepted under `0001`. `prepared` operations get a `dispatch` row. `dispatching`, `awaiting_verification`, and `unknown` operations get a `verify` row, because they may already have reached the provider.
- Down migrations refuse to destroy ledger data. `0002.down` stops while undispatched outbox work, evidence, or grants exist. `0001.down` stops while any intent exists. To roll back a deployment that has accepted work, deploy the previous code against the newer schema, because migrations only add. Down migrations are for empty or archived databases.
- `0001.down` does not drop the cluster-wide `afi_app` role.

## Tests

The tests run against a real PostgreSQL server. Each test case gets its own database.

```bash
docker compose -f tests/persistence/compose.yaml up -d --wait
GATEWAY_TEST_POSTGRES_DSN=postgresql://postgres:postgres@127.0.0.1:55432/postgres python -m unittest discover -s tests -v
```

Without `GATEWAY_TEST_POSTGRES_DSN`, or without the `postgres` extra, these tests are skipped and the default suite needs no database. They do not prove production recovery: failover, PITR, and replica lag are untested.
