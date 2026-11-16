-- Refused while decision records exist: dropping them would lose the operator audit of planner decisions.
LOCK TABLE intake_decisions IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM intake_decisions) THEN
    RAISE EXCEPTION 'refusing to roll back: intake decisions exist';
  END IF;
END $$;

DROP TABLE intake_decisions;
