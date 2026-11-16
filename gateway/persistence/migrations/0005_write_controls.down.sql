-- Dropping a paused tenant's row would turn its writes back on: refuse until it is re-enabled.
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM write_controls WHERE NOT writes_enabled) THEN
    RAISE EXCEPTION 'write_controls: a tenant has writes disabled; re-enable it before rolling back';
  END IF;
END $$;

DROP TABLE write_controls;
