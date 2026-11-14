-- Single-use OAuth authorization state for operator connection flows (gateway/identity/oauth_state.py).
-- Only the SHA-256 digest of the browser-carried state is stored. No row-level security: the callback
-- consumes by digest before it knows the tenant, and consume_state then checks the bound tenant,
-- operator session and adapter. The digest of a 256-bit random secret is not guessable.
CREATE TABLE authorization_states (
  digest text PRIMARY KEY CHECK (digest ~ '^[0-9a-f]{64}$'),
  tenant_id text NOT NULL REFERENCES tenants (id),
  operator_session_id text NOT NULL,
  adapter_id text NOT NULL,
  connection_id text NOT NULL,
  expected_account_id text,
  expires_at timestamptz NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX authorization_states_expiry ON authorization_states (expires_at);

-- DELETE is how a state is consumed; it is the only table the application may delete from.
GRANT SELECT, INSERT, DELETE ON authorization_states TO afi_app;
