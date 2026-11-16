-- Planner decision records for operators (gateway/intake/decisions.py): codes and counts only, never outcome
-- text. Append-only.

CREATE TABLE intake_decisions (
  tenant_id text NOT NULL REFERENCES tenants (id),
  id text NOT NULL,
  principal_id text NOT NULL,
  revision integer NOT NULL,
  input_digest text NOT NULL,
  outcome_kind text NOT NULL,
  decision text NOT NULL,
  code text,
  capabilities jsonb NOT NULL,
  step_kinds jsonb NOT NULL,
  notices jsonb NOT NULL,
  citations jsonb NOT NULL,
  planner_id text NOT NULL,
  planner_version text NOT NULL,
  evidence_class text NOT NULL,
  model_calls integer NOT NULL,
  known_cost_micros bigint,
  latency_ms double precision NOT NULL,
  created_at timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, id)
);
CREATE INDEX intake_decisions_by_tenant ON intake_decisions (tenant_id, created_at);
CREATE TRIGGER intake_decisions_immutable BEFORE UPDATE OR DELETE ON intake_decisions
  FOR EACH ROW EXECUTE FUNCTION afi_forbid_mutation();

ALTER TABLE intake_decisions ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON intake_decisions
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

GRANT SELECT, INSERT ON intake_decisions TO afi_app;
