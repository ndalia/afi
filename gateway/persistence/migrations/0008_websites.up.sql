-- Website records and their inspection jobs (gateway/websites). Identity columns are immutable; a finished
-- inspection is immutable. `seq` orders inspections of one website by request order across processes, so an
-- older job finishing late cannot replace a newer request's status. `lease_expires_at` lets any process
-- report a job interrupted once the process that owned it stopped renewing it.

CREATE TABLE websites (
  tenant_id text NOT NULL REFERENCES tenants (id),
  id text NOT NULL,
  submitted_url text NOT NULL,
  normalized_url text NOT NULL,
  origin text NOT NULL,
  descriptor_url text,
  status text NOT NULL,
  created_at timestamptz NOT NULL,
  created_by text NOT NULL,
  inspected_at timestamptz,
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, normalized_url)
);

CREATE TABLE website_inspections (
  tenant_id text NOT NULL,
  id text NOT NULL,
  seq bigint GENERATED ALWAYS AS IDENTITY,
  website_id text NOT NULL,
  descriptor_url text,
  state text NOT NULL CHECK (state IN ('queued', 'running', 'completed', 'interrupted')),
  result text,
  egress_profile text NOT NULL,
  requested_at timestamptz NOT NULL,
  requested_by text NOT NULL,
  started_at timestamptz,
  completed_at timestamptz,
  lease_expires_at timestamptz,
  report jsonb,
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, website_id) REFERENCES websites (tenant_id, id)
);
CREATE INDEX website_inspections_by_tenant ON website_inspections (tenant_id, requested_at);
CREATE INDEX website_inspections_unfinished ON website_inspections (tenant_id) WHERE state IN ('queued', 'running');
CREATE INDEX website_inspections_by_website ON website_inspections (tenant_id, website_id, seq);

CREATE FUNCTION afi_guard_website() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (NEW.tenant_id, NEW.id, NEW.submitted_url, NEW.normalized_url, NEW.origin, NEW.created_at, NEW.created_by)
     IS DISTINCT FROM
     (OLD.tenant_id, OLD.id, OLD.submitted_url, OLD.normalized_url, OLD.origin, OLD.created_at, OLD.created_by) THEN
    RAISE EXCEPTION 'website identity is immutable';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER websites_identity BEFORE UPDATE ON websites FOR EACH ROW EXECUTE FUNCTION afi_guard_website();
CREATE TRIGGER websites_no_delete BEFORE DELETE ON websites FOR EACH ROW EXECUTE FUNCTION afi_forbid_mutation();

CREATE FUNCTION afi_guard_website_inspection() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.state IN ('completed', 'interrupted') THEN
    RAISE EXCEPTION 'a finished website inspection is immutable';
  END IF;
  IF (NEW.tenant_id, NEW.id, NEW.seq, NEW.website_id, NEW.descriptor_url, NEW.egress_profile, NEW.requested_at,
      NEW.requested_by) IS DISTINCT FROM
     (OLD.tenant_id, OLD.id, OLD.seq, OLD.website_id, OLD.descriptor_url, OLD.egress_profile, OLD.requested_at,
      OLD.requested_by) THEN
    RAISE EXCEPTION 'website inspection request is immutable';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER website_inspections_guard BEFORE UPDATE ON website_inspections
  FOR EACH ROW EXECUTE FUNCTION afi_guard_website_inspection();
CREATE TRIGGER website_inspections_no_delete BEFORE DELETE ON website_inspections
  FOR EACH ROW EXECUTE FUNCTION afi_forbid_mutation();

ALTER TABLE websites ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON websites
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
ALTER TABLE website_inspections ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON website_inspections
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

GRANT SELECT, INSERT, UPDATE ON websites, website_inspections TO afi_app;
