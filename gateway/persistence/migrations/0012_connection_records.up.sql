-- Connection records (gateway/connections) with their check runs, audit events and connection-lab runs.
-- Documents are jsonb so the record can grow; every row is tenant-scoped under row-level security, and another
-- tenant's id is indistinguishable from a missing one. Check runs, events and lab runs are evidence and
-- append-only; a lab run's idempotency key is unique per tenant and actor. Nothing is deleted.

CREATE TABLE connection_records (
  tenant_id text NOT NULL REFERENCES tenants (id),
  id text NOT NULL,
  revision integer NOT NULL,
  document jsonb NOT NULL,
  created_at timestamptz NOT NULL,
  updated_at timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, id)
);
CREATE INDEX connection_records_tenant ON connection_records (tenant_id, created_at, id);

CREATE TABLE connection_check_runs (
  tenant_id text NOT NULL,
  id text NOT NULL,
  connection_id text NOT NULL,
  document jsonb NOT NULL,
  created_at timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, connection_id) REFERENCES connection_records (tenant_id, id)
);
CREATE INDEX connection_check_runs_connection ON connection_check_runs (tenant_id, connection_id, created_at, id);

CREATE TABLE connection_events (
  seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id text NOT NULL,
  connection_id text NOT NULL,
  type text NOT NULL,
  actor_id text NOT NULL,
  revision integer NOT NULL,
  data jsonb NOT NULL,
  created_at timestamptz NOT NULL,
  FOREIGN KEY (tenant_id, connection_id) REFERENCES connection_records (tenant_id, id)
);
CREATE INDEX connection_events_connection ON connection_events (tenant_id, connection_id, seq);

CREATE TABLE lab_runs (
  tenant_id text NOT NULL,
  id text NOT NULL,
  actor_id text NOT NULL,
  idempotency_key text NOT NULL,
  request_hash text NOT NULL,
  connection_id text NOT NULL,
  document jsonb NOT NULL,
  created_at timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, actor_id, idempotency_key),
  FOREIGN KEY (tenant_id, connection_id) REFERENCES connection_records (tenant_id, id)
);
CREATE INDEX lab_runs_connection ON lab_runs (tenant_id, connection_id, created_at, id);

CREATE FUNCTION afi_guard_connection_record() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (NEW.tenant_id, NEW.id, NEW.created_at) IS DISTINCT FROM (OLD.tenant_id, OLD.id, OLD.created_at) THEN
    RAISE EXCEPTION 'connection identity is immutable';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER connection_records_identity BEFORE UPDATE ON connection_records
  FOR EACH ROW EXECUTE FUNCTION afi_guard_connection_record();


CREATE TRIGGER connection_records_no_delete BEFORE DELETE ON connection_records
  FOR EACH ROW EXECUTE FUNCTION afi_forbid_mutation();
CREATE TRIGGER lab_runs_immutable BEFORE UPDATE OR DELETE ON lab_runs FOR EACH ROW EXECUTE FUNCTION afi_forbid_mutation();
CREATE TRIGGER connection_check_runs_immutable BEFORE UPDATE OR DELETE ON connection_check_runs
  FOR EACH ROW EXECUTE FUNCTION afi_forbid_mutation();
CREATE TRIGGER connection_events_immutable BEFORE UPDATE OR DELETE ON connection_events
  FOR EACH ROW EXECUTE FUNCTION afi_forbid_mutation();

ALTER TABLE connection_records ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON connection_records
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
ALTER TABLE connection_check_runs ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON connection_check_runs
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
ALTER TABLE connection_events ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON connection_events
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
ALTER TABLE lab_runs ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON lab_runs
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

GRANT SELECT, INSERT, UPDATE ON connection_records TO afi_app;
GRANT SELECT, INSERT ON connection_check_runs TO afi_app;
GRANT SELECT, INSERT ON connection_events TO afi_app;
GRANT SELECT, INSERT ON lab_runs TO afi_app;
