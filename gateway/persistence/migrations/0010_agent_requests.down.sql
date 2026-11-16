-- Refused while agent requests exist: dropping them would lose request history and idempotency records. The
-- lock makes the check see every committed row and blocks new requests until the drop.
LOCK TABLE agent_requests, agent_continuations IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM agent_requests) THEN
    RAISE EXCEPTION 'refusing to roll back: agent requests exist';
  END IF;
END $$;

DROP TABLE agent_continuations, agent_requests;
DROP FUNCTION afi_guard_agent_request();
