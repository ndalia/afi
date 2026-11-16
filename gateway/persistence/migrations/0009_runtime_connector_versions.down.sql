-- Refused while runtime versions exist: operations may pin them, and dropping their columns would erase
-- which tenant registered them. The lock makes the check see every committed row.
LOCK TABLE connector_versions IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM connector_versions WHERE source = 'runtime') THEN
    RAISE EXCEPTION 'refusing to roll back: runtime connector versions exist';
  END IF;
END
$$;

REVOKE INSERT (ref, digest, source, tenant_id, pin) ON connector_versions FROM afi_app;
DROP POLICY runtime_registration ON connector_versions;
DROP POLICY versions_readable ON connector_versions;
ALTER TABLE connector_versions DISABLE ROW LEVEL SECURITY;
ALTER TABLE connector_versions DROP CONSTRAINT connector_versions_runtime_pinned,
  DROP COLUMN pin, DROP COLUMN tenant_id, DROP COLUMN source;
