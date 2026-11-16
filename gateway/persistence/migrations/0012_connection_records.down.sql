-- Refused while connections exist: dropping them would lose check evidence, audit events and lab idempotency
-- records. The lock makes the check see every committed row and blocks new connections until the drop.
LOCK TABLE connection_records, connection_check_runs, connection_events, lab_runs IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM connection_records) THEN
    RAISE EXCEPTION 'refusing to roll back: connection records exist';
  END IF;
END $$;

DROP TABLE lab_runs, connection_events, connection_check_runs, connection_records;
DROP FUNCTION afi_guard_connection_record();
