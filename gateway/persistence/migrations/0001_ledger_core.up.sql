-- Core tenant-scoped ledger: tenants, immutable policy/plan versions, intents,
-- ordered events, approvals, and operations. Requires PostgreSQL 13+.

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'afi_app') THEN
    CREATE ROLE afi_app NOLOGIN;
  END IF;
END
$$;

CREATE FUNCTION afi_forbid_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION '% rows are immutable', TG_TABLE_NAME USING ERRCODE = 'restrict_violation';
END
$$;

CREATE TABLE tenants (
  id text PRIMARY KEY,
  name text NOT NULL,
  policy_version integer NOT NULL DEFAULT 0 CHECK (policy_version >= 0),
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE policy_versions (
  tenant_id text NOT NULL REFERENCES tenants (id),
  version integer NOT NULL CHECK (version > 0),
  document jsonb NOT NULL,
  published_by text NOT NULL,
  published_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, version)
);

CREATE TABLE workflow_versions (
  ref text PRIMARY KEY,
  digest text NOT NULL,
  registered_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE connector_versions (
  ref text PRIMARY KEY,
  digest text NOT NULL,
  registered_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE intents (
  tenant_id text NOT NULL REFERENCES tenants (id),
  id text NOT NULL,
  principal_id text NOT NULL,
  customer_id text,
  idempotency_key text NOT NULL,
  request_hash text NOT NULL,
  capability text NOT NULL,
  status text NOT NULL,
  policy_version integer NOT NULL,
  document jsonb NOT NULL,
  version integer NOT NULL DEFAULT 1,
  event_seq bigint NOT NULL DEFAULT 0,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, principal_id, idempotency_key),
  FOREIGN KEY (tenant_id, policy_version) REFERENCES policy_versions (tenant_id, version)
);
CREATE INDEX intents_recent ON intents (tenant_id, created_at DESC);
CREATE INDEX intents_by_status ON intents (tenant_id, status);

CREATE TABLE intent_events (
  tenant_id text NOT NULL,
  intent_id text NOT NULL,
  seq bigint NOT NULL CHECK (seq > 0),
  type text NOT NULL,
  data jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, intent_id, seq),
  FOREIGN KEY (tenant_id, intent_id) REFERENCES intents (tenant_id, id)
);
CREATE INDEX intent_events_by_type ON intent_events (tenant_id, type);

CREATE TABLE plans (
  tenant_id text NOT NULL,
  id text NOT NULL,
  intent_id text NOT NULL,
  plan_hash text NOT NULL,
  document jsonb NOT NULL,
  policy_version integer NOT NULL,
  workflow_version text NOT NULL REFERENCES workflow_versions (ref),
  connector_version text NOT NULL REFERENCES connector_versions (ref),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, intent_id, plan_hash),
  FOREIGN KEY (tenant_id, intent_id) REFERENCES intents (tenant_id, id),
  FOREIGN KEY (tenant_id, policy_version) REFERENCES policy_versions (tenant_id, version)
);

CREATE TABLE approvals (
  tenant_id text NOT NULL,
  id text NOT NULL,
  intent_id text NOT NULL,
  plan_id text NOT NULL,
  plan_hash text NOT NULL,
  policy_version integer NOT NULL,
  principal_id text NOT NULL,
  customer_id text,
  constraints jsonb NOT NULL,
  status text NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending', 'approved', 'denied', 'expired', 'stale', 'invalidated')),
  expires_at timestamptz NOT NULL,
  decided_by text,
  decided_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, plan_id) REFERENCES plans (tenant_id, id),
  FOREIGN KEY (tenant_id, intent_id) REFERENCES intents (tenant_id, id),
  CHECK ((status = 'pending') = (decided_at IS NULL))
);
CREATE UNIQUE INDEX approvals_one_pending ON approvals (tenant_id, intent_id) WHERE status = 'pending';
CREATE INDEX approvals_pending_by_policy ON approvals (tenant_id, policy_version) WHERE status = 'pending';

CREATE TABLE operations (
  tenant_id text NOT NULL,
  id text NOT NULL,
  intent_id text NOT NULL,
  approval_id text,
  operation_key text NOT NULL,
  state text NOT NULL DEFAULT 'prepared'
    CHECK (state IN ('prepared', 'dispatching', 'awaiting_verification', 'unknown',
                     'verified', 'failed', 'aborted', 'escalated')),
  request jsonb NOT NULL,
  provider_ref text,
  attempt_count integer NOT NULL DEFAULT 0,
  verify_attempts integer NOT NULL DEFAULT 0,
  next_attempt_at timestamptz,
  lease_owner text,
  lease_token bigint NOT NULL DEFAULT 0,
  lease_expires_at timestamptz,
  first_dispatched_at timestamptz,
  escalated_at timestamptz,
  last_error_class text,
  grant_id text,
  write_connector_id text NOT NULL,
  verify_connector_id text NOT NULL,
  pin jsonb,
  workflow_version text NOT NULL REFERENCES workflow_versions (ref),
  connector_version text NOT NULL REFERENCES connector_versions (ref),
  version integer NOT NULL DEFAULT 1,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, intent_id),
  UNIQUE (tenant_id, operation_key),
  FOREIGN KEY (tenant_id, intent_id) REFERENCES intents (tenant_id, id),
  FOREIGN KEY (tenant_id, approval_id) REFERENCES approvals (tenant_id, id)
);
CREATE INDEX operations_due ON operations (tenant_id, state, next_attempt_at);

CREATE FUNCTION afi_guard_operation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.operation_key <> OLD.operation_key OR NEW.request <> OLD.request
     OR NEW.intent_id <> OLD.intent_id THEN
    RAISE EXCEPTION 'operation identity and request are immutable' USING ERRCODE = 'restrict_violation';
  END IF;
  IF OLD.state IN ('verified', 'failed', 'aborted') THEN
    RAISE EXCEPTION 'operation % is terminal (%)', OLD.id, OLD.state USING ERRCODE = 'restrict_violation';
  END IF;
  RETURN NEW;
END
$$;

CREATE TRIGGER operations_guard BEFORE UPDATE ON operations
  FOR EACH ROW EXECUTE FUNCTION afi_guard_operation();
CREATE TRIGGER policy_versions_immutable BEFORE UPDATE OR DELETE ON policy_versions
  FOR EACH ROW EXECUTE FUNCTION afi_forbid_mutation();
CREATE TRIGGER plans_immutable BEFORE UPDATE OR DELETE ON plans
  FOR EACH ROW EXECUTE FUNCTION afi_forbid_mutation();
CREATE TRIGGER intent_events_immutable BEFORE UPDATE OR DELETE ON intent_events
  FOR EACH ROW EXECUTE FUNCTION afi_forbid_mutation();
CREATE TRIGGER workflow_versions_immutable BEFORE UPDATE OR DELETE ON workflow_versions
  FOR EACH ROW EXECUTE FUNCTION afi_forbid_mutation();
CREATE TRIGGER connector_versions_immutable BEFORE UPDATE OR DELETE ON connector_versions
  FOR EACH ROW EXECUTE FUNCTION afi_forbid_mutation();

-- Row-level isolation. The application role is never the table owner, so these
-- policies apply to it; the migration owner administers tenants and versions.
ALTER TABLE tenants ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON tenants
  USING (id = current_setting('app.tenant_id', true))
  WITH CHECK (id = current_setting('app.tenant_id', true));

DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['policy_versions', 'intents', 'intent_events', 'plans', 'approvals', 'operations']
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format($p$CREATE POLICY tenant_isolation ON %I
      USING (tenant_id = current_setting('app.tenant_id', true))
      WITH CHECK (tenant_id = current_setting('app.tenant_id', true))$p$, t);
  END LOOP;
END
$$;

GRANT SELECT, UPDATE (policy_version) ON tenants TO afi_app;
GRANT SELECT, INSERT ON policy_versions, intent_events, plans TO afi_app;
GRANT SELECT ON workflow_versions, connector_versions TO afi_app;
GRANT SELECT, INSERT, UPDATE ON intents, approvals, operations TO afi_app;
