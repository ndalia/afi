-- Refused while it would drop undispatched work, evidence, or grants.
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM outbox WHERE completed_at IS NULL) THEN
    RAISE EXCEPTION 'refusing to roll back: outbox has undispatched work';
  END IF;
  IF EXISTS (SELECT 1 FROM verification_evidence) OR EXISTS (SELECT 1 FROM grants) THEN
    RAISE EXCEPTION 'refusing to roll back: verification evidence or grants exist';
  END IF;
END
$$;

DROP TABLE grants, verification_evidence, outbox;
DROP FUNCTION afi_guard_grant();
