-- Append-only audit of privileged provisioning commands run with the migration/owner role: who ran
-- the command, when, against which tenant, and what it created. The application role may only read.

CREATE TABLE provisioning_events (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id text NOT NULL REFERENCES tenants (id),
  type text NOT NULL,
  actor text NOT NULL,
  data jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX provisioning_events_by_tenant ON provisioning_events (tenant_id, created_at);
CREATE TRIGGER provisioning_events_immutable BEFORE UPDATE OR DELETE ON provisioning_events
  FOR EACH ROW EXECUTE FUNCTION afi_forbid_mutation();

ALTER TABLE provisioning_events ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON provisioning_events
  USING (tenant_id = current_setting('app.tenant_id', true));

GRANT SELECT ON provisioning_events TO afi_app;
