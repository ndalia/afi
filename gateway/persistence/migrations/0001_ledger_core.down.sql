-- Rolling back the core ledger destroys accepted work, so it is refused once any
-- intent exists. The afi_app role is cluster-wide and is intentionally kept. The lock blocks concurrent
-- intake between the check and the drop.
LOCK TABLE intents IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM intents) THEN
    RAISE EXCEPTION 'refusing to drop the ledger: intents exist; export and archive them first';
  END IF;
END
$$;

DROP TABLE operations, approvals, plans, intent_events, intents,
  connector_versions, workflow_versions, policy_versions, tenants;
DROP FUNCTION afi_guard_operation();
DROP FUNCTION afi_forbid_mutation();
