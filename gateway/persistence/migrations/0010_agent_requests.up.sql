-- Company-agent requests (gateway/agent) and their continuation keys. A request is owned by the agent principal
-- (and customer) that submitted it; `request_key` makes a resubmission return the same request, and a
-- continuation key is recorded with the revision it produced in the same transaction as the new document.
-- Identity columns are immutable; continuation records are append-only.

CREATE TABLE agent_requests (
  tenant_id text NOT NULL REFERENCES tenants (id),
  id text NOT NULL,
  principal_id text NOT NULL,
  customer_id text,
  request_key text NOT NULL,
  request_hash text NOT NULL,
  document jsonb NOT NULL,
  created_at timestamptz NOT NULL,
  updated_at timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, principal_id, request_key)
);

CREATE TABLE agent_continuations (
  tenant_id text NOT NULL,
  principal_id text NOT NULL,
  request_id text NOT NULL,
  continuation_key text NOT NULL,
  request_hash text NOT NULL,
  revision integer NOT NULL,
  created_at timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, principal_id, request_id, continuation_key),
  FOREIGN KEY (tenant_id, request_id) REFERENCES agent_requests (tenant_id, id)
);

CREATE FUNCTION afi_guard_agent_request() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (NEW.tenant_id, NEW.id, NEW.principal_id, NEW.customer_id, NEW.request_key, NEW.request_hash, NEW.created_at)
     IS DISTINCT FROM
     (OLD.tenant_id, OLD.id, OLD.principal_id, OLD.customer_id, OLD.request_key, OLD.request_hash, OLD.created_at) THEN
    RAISE EXCEPTION 'agent request identity is immutable';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER agent_requests_identity BEFORE UPDATE ON agent_requests
  FOR EACH ROW EXECUTE FUNCTION afi_guard_agent_request();
CREATE TRIGGER agent_requests_no_delete BEFORE DELETE ON agent_requests
  FOR EACH ROW EXECUTE FUNCTION afi_forbid_mutation();
CREATE TRIGGER agent_continuations_immutable BEFORE UPDATE OR DELETE ON agent_continuations
  FOR EACH ROW EXECUTE FUNCTION afi_forbid_mutation();

ALTER TABLE agent_requests ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON agent_requests
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
ALTER TABLE agent_continuations ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON agent_continuations
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

GRANT SELECT, INSERT, UPDATE ON agent_requests TO afi_app;
GRANT SELECT, INSERT ON agent_continuations TO afi_app;
