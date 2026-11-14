-- Transactional outbox for durable dispatch, append-only verification evidence,
-- and persisted customer delegation grants.

CREATE TABLE outbox (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id text NOT NULL,
  operation_id text NOT NULL,
  kind text NOT NULL CHECK (kind IN ('dispatch', 'verify')),
  available_at timestamptz NOT NULL DEFAULT now(),
  attempts integer NOT NULL DEFAULT 0,
  lease_owner text,
  lease_token bigint,
  lease_expires_at timestamptz,
  last_error text,
  completed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (tenant_id, operation_id) REFERENCES operations (tenant_id, id)
);
CREATE UNIQUE INDEX outbox_one_open_per_kind ON outbox (tenant_id, operation_id, kind)
  WHERE completed_at IS NULL;
CREATE INDEX outbox_ready ON outbox (kind, available_at, id) WHERE completed_at IS NULL;

-- Accepted work from 0001 has no dispatch record yet: enqueue it rather than lose it.
INSERT INTO outbox (tenant_id, operation_id, kind)
SELECT tenant_id, id, 'dispatch' FROM operations WHERE state = 'prepared';
INSERT INTO outbox (tenant_id, operation_id, kind)
SELECT tenant_id, id, 'verify' FROM operations WHERE state IN ('dispatching', 'awaiting_verification', 'unknown');

CREATE TABLE verification_evidence (
  tenant_id text NOT NULL,
  id bigint GENERATED ALWAYS AS IDENTITY,
  operation_id text NOT NULL,
  outcome text NOT NULL CHECK (outcome IN ('matched', 'mismatch', 'absent', 'unavailable')),
  connector_id text NOT NULL,
  document jsonb NOT NULL,
  observed_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, operation_id) REFERENCES operations (tenant_id, id)
);
CREATE INDEX verification_evidence_by_operation ON verification_evidence (tenant_id, operation_id, id);
CREATE TRIGGER verification_evidence_immutable BEFORE UPDATE OR DELETE ON verification_evidence
  FOR EACH ROW EXECUTE FUNCTION afi_forbid_mutation();

CREATE TABLE grants (
  tenant_id text NOT NULL REFERENCES tenants (id),
  id text NOT NULL,
  client_id text NOT NULL,
  customer_id text NOT NULL,
  scopes text[] NOT NULL,
  allowed_resources text[],
  consented_at timestamptz NOT NULL,
  expires_at timestamptz NOT NULL,
  revoked_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id),
  CHECK (expires_at > consented_at)
);
CREATE UNIQUE INDEX grants_one_active ON grants (tenant_id, client_id, customer_id) WHERE revoked_at IS NULL;

CREATE FUNCTION afi_guard_grant() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (to_jsonb(NEW) - 'revoked_at' - 'updated_at') <> (to_jsonb(OLD) - 'revoked_at' - 'updated_at')
     OR (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at) THEN
    RAISE EXCEPTION 'grants are immutable except for a single revocation' USING ERRCODE = 'restrict_violation';
  END IF;
  RETURN NEW;
END
$$;
CREATE TRIGGER grants_guard BEFORE UPDATE ON grants FOR EACH ROW EXECUTE FUNCTION afi_guard_grant();
CREATE TRIGGER grants_no_delete BEFORE DELETE ON grants FOR EACH ROW EXECUTE FUNCTION afi_forbid_mutation();

-- The outbox holds identifiers and scheduling state only, so cross-tenant
-- claiming does not expose tenant data; operations stay under RLS.
ALTER TABLE verification_evidence ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON verification_evidence
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
ALTER TABLE grants ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON grants
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

GRANT SELECT, INSERT, UPDATE ON outbox TO afi_app;
GRANT SELECT, INSERT ON verification_evidence TO afi_app;
GRANT SELECT, INSERT, UPDATE (revoked_at, updated_at) ON grants TO afi_app;
