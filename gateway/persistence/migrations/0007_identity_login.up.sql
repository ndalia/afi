-- Identity login must resolve the tenant before applying tenant RLS. These
-- pre-auth lookup tables deliberately have no RLS and no public listing API.
-- Browser state/session/API credentials are indexed by SHA-256 digest only.
-- Account/client provisioning is restricted to the migration owner through the
-- administrator CLI. The runtime role can only read these authority mappings.
CREATE TABLE auth_accounts (
  issuer text NOT NULL,
  subject text NOT NULL,
  role text NOT NULL CHECK (role IN ('operator', 'customer')),
  tenant_id text NOT NULL REFERENCES tenants(id),
  customer_id text,
  permissions text NOT NULL,
  active integer NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
  PRIMARY KEY (issuer, subject, role),
  CHECK ((role='customer' AND customer_id IS NOT NULL) OR (role='operator' AND customer_id IS NULL))
);
CREATE TABLE auth_clients (
  tenant_id text NOT NULL REFERENCES tenants(id),
  client_id text NOT NULL,
  display_name text NOT NULL,
  scopes text NOT NULL,
  active integer NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
  PRIMARY KEY (tenant_id, client_id)
);
ALTER TABLE auth_clients ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON auth_clients
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

CREATE TABLE auth_login_states (
  state_hash text PRIMARY KEY CHECK (state_hash ~ '^[0-9a-f]{64}$'),
  role text NOT NULL CHECK (role IN ('operator', 'customer')),
  verifier text NOT NULL,
  nonce text NOT NULL,
  binding_hash text NOT NULL CHECK (binding_hash ~ '^[0-9a-f]{64}$'),
  expires_at bigint NOT NULL
);
CREATE INDEX auth_login_states_expiry ON auth_login_states(expires_at);
CREATE TABLE auth_sessions (
  sid_hash text PRIMARY KEY CHECK (sid_hash ~ '^[0-9a-f]{64}$'),
  issuer text NOT NULL,
  subject text NOT NULL,
  role text NOT NULL,
  csrf text NOT NULL,
  created_at bigint NOT NULL,
  last_seen bigint NOT NULL,
  expires_at bigint NOT NULL CHECK (expires_at > created_at),
  FOREIGN KEY (issuer,subject,role) REFERENCES auth_accounts(issuer,subject,role)
);
CREATE INDEX auth_sessions_expiry ON auth_sessions(expires_at);
CREATE TABLE auth_delegation_tokens (
  token_hash text PRIMARY KEY CHECK (token_hash ~ '^[0-9a-f]{64}$'),
  tenant_id text NOT NULL REFERENCES tenants(id),
  grant_id text NOT NULL,
  expires_at bigint NOT NULL,
  FOREIGN KEY (tenant_id,grant_id) REFERENCES grants(tenant_id,id)
);
GRANT SELECT ON auth_accounts, auth_clients TO afi_app;
GRANT SELECT, INSERT, DELETE ON auth_login_states TO afi_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON auth_sessions TO afi_app;
GRANT SELECT, INSERT ON auth_delegation_tokens TO afi_app;
