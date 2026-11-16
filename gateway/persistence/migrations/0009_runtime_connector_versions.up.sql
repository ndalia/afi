-- Connector versions for connections published at runtime (gateway/connections). An accepted operation
-- references the exact version it pinned (operations.connector_version); a runtime connection's version
-- is registered by the application, under its tenant, before any operation can pin it. Rows stay
-- immutable (connector_versions_immutable): connection health or state never rewrites a version.

ALTER TABLE connector_versions
  ADD COLUMN source text NOT NULL DEFAULT 'provisioned' CHECK (source IN ('provisioned', 'runtime')),
  ADD COLUMN tenant_id text REFERENCES tenants (id),
  ADD COLUMN pin jsonb,
  ADD CONSTRAINT connector_versions_runtime_pinned
    CHECK (source = 'provisioned' OR (tenant_id IS NOT NULL AND pin IS NOT NULL AND ref = 'pin:' || digest));

-- Provisioned versions are global: the migration role registers the process-wide connectors every tenant
-- shares. A runtime version belongs to the tenant whose connection published it, and only that tenant reads
-- it (the engine checks a version inside the operation's tenant-bound transaction; foreign keys ignore RLS).
-- The application may only add runtime versions for the tenant its transaction is bound to.
ALTER TABLE connector_versions ENABLE ROW LEVEL SECURITY;
CREATE POLICY versions_readable ON connector_versions FOR SELECT
  USING (source = 'provisioned' OR tenant_id = current_setting('app.tenant_id', true));
CREATE POLICY runtime_registration ON connector_versions FOR INSERT
  WITH CHECK (source = 'runtime' AND tenant_id = current_setting('app.tenant_id', true));

GRANT INSERT (ref, digest, source, tenant_id, pin) ON connector_versions TO afi_app;
