# Deploy, roll back and restore

The [hosted staging bundle](../../deploy/hosted/README.md) now prepares AFI, Keycloak,
PostgreSQL and TLS on one Docker host. Cloud hosting, spending budget and DNS names are
not selected, so no hosted environment has been deployed. Its runbook covers the online
acceptance journey, private administration and first-business onboarding. The older local
SQLite procedure below remains specific to the local demo.

## Local container (exists, CI-checked)

```bash
docker compose up --build -d && curl -s localhost:8000/healthz
```

CI builds the wheel and the image and polls `/healthz` on every PR (`.github/workflows/ci.yml`).

## Roll back (local)

Images are not versioned or pushed anywhere. Roll back by checking out the previous commit and
rebuilding. The SQLite schema is created with `CREATE TABLE IF NOT EXISTS` and has no
migrations, so an older revision opens a newer database unchanged.

## Back up and restore (local SQLite)

```bash
python -c "import sqlite3, sys; sqlite3.connect('data/gateway.db').backup(sqlite3.connect(sys.argv[1]))" data/gateway-$(date +%Y%m%dT%H%M%S).db   # online, consistent copy
docker compose down && cp data/gateway-<stamp>.db data/gateway.db && docker compose up -d
```

After a restore, re-run `GET /v1/metrics` and list `verification_pending` intents: a write that
reached the provider after the backup is missing locally and must be found by reconciliation, not
recreated.

## Needed before a staging environment

Each item waits on a decision in [launch-blockers.md](launch-blockers.md): the host and network
boundary, TLS, a managed PostgreSQL with migrations and point-in-time restore, a secret store,
versioned image tags with a one-command rollback, and a restore drill in an authorized disposable
environment with its evidence recorded here.
