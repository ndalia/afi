-- Short-lived, tenant-scoped cache of connector reads for the engine (PostgreSQL mode), shared by
-- every gateway replica so a policy change or verified write invalidates it everywhere.

CREATE TABLE read_cache (
  tenant_id text NOT NULL REFERENCES tenants (id),
  key text NOT NULL,
  data jsonb NOT NULL,
  expires_at double precision NOT NULL,
  PRIMARY KEY (tenant_id, key)
);
CREATE INDEX read_cache_expiry ON read_cache (tenant_id, expires_at);

ALTER TABLE read_cache ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON read_cache
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

GRANT SELECT, INSERT, UPDATE, DELETE ON read_cache TO afi_app;
