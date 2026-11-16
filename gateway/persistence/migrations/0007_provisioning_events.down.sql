-- Refused while it would drop the audit trail of provisioned grants. The lock makes the check see every
-- committed row and blocks new events until the drop.
LOCK TABLE provisioning_events IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM provisioning_events) THEN
    RAISE EXCEPTION 'refusing to roll back: provisioning_events holds audit history';
  END IF;
END
$$;

DROP TABLE provisioning_events;
