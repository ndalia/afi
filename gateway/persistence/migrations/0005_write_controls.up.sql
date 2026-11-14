-- Each tenant's write kill switch. No row means the tenant never paused writes; the global switch is
-- GATEWAY_WRITES_ENABLED. A flip locks the tenant row the dispatch guard holds FOR SHARE, so they serialize.

CREATE TABLE write_controls (
  tenant_id text PRIMARY KEY REFERENCES tenants (id),
  writes_enabled boolean NOT NULL,
  updated_by text NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE write_controls ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON write_controls
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

GRANT SELECT, INSERT, UPDATE ON write_controls TO afi_app;
