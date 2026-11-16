# Plain-language operation receipts (prototype)

`GET /v1/intents/{intent_id}/receipt` requires an operator with viewer permission.
It returns `operation-receipt/v1`, a tenant-scoped projection of the intent ledger,
including authorization, policy, operator decision, company confirmation and open
questions. The journey detail dialog also shows this receipt, with plain-text and
JSON copy actions. This is not a legal invoice. Like the existing intent GET, the
read path settles worker results and may automatically reconcile verified work;
it does not dispatch a write. Mock and sandbox receipts are explicitly simulated.

## Local fake-provider walkthrough

From the repo root, start the fake company's system in terminal one:

```bash
.venv/bin/python -m gateway.commerce.fake_provider --port 8091 --db data/receipt-provider.db \
  --tenant-token maison_demo=tok-maison --admin-token fake-admin-token
```

In terminal two, generate a sandbox company profile (the credential is referenced,
not embedded). `data/` is local runtime state and must not be committed:

```bash
mkdir -p data
.venv/bin/python -c 'import json; from pathlib import Path; Path("data/receipt-company.json").write_text(json.dumps({"tenant_id":"maison_demo","display_name":"Maison Demo","environment":"sandbox","capabilities":["products.search","orders.track","returns.create"],"connectors":[{"id":"oms","kind":"http","provider":"Fake OMS","roles":["read","write","verify"],"credential_ref":"MAISON_DEMO_OMS_TOKEN","settings":{"base_url":"http://127.0.0.1:8091","timeout_ms":400,"idempotent_writes":True,"lookup_by_operation":True}}],"bindings":{"read":"oms","write":"oms","verify":"oms"}}))'
MAISON_DEMO_OMS_TOKEN=tok-maison GATEWAY_COMPANY_CONFIG=data/receipt-company.json \
  GATEWAY_DB_PATH=data/receipt-gateway.db .venv/bin/python -m uvicorn gateway.app:app --host 127.0.0.1 --port 8000
```

In terminal three, use this helper to request a plan and approve or deny it, then
print its receipt. Each example uses a different order; use fresh database paths
for a repeat walkthrough. Demo credentials below are local fixtures only.

```bash
receipt_demo() {
  ORDER="$1" DECISION="$2" .venv/bin/python - <<'PY'
import json, os, uuid, httpx
with httpx.Client(base_url="http://127.0.0.1:8000", timeout=15) as c:
    agent = {"Authorization": "Bearer demo-agent-key", "Idempotency-Key": str(uuid.uuid4())}
    operator = {"Authorization": "Bearer demo-operator-key"}
    intent = c.post("/v1/intents", headers=agent, json={"capability": "returns.create", "input": {"order_id": os.environ["ORDER"], "reason": "Wrong item"}}).raise_for_status().json()
    c.post(f"/v1/intents/{intent['id']}/approval", headers=operator, json={"decision": os.environ["DECISION"], "plan_hash": intent["approval"]["plan_hash"]}).raise_for_status()
    receipt = c.get(f"/v1/intents/{intent['id']}/receipt", headers=operator).raise_for_status().json()
    print(json.dumps(receipt, indent=2))
PY
}
receipt_demo ord_1001 approve  # approved + connector verified
receipt_demo ord_1004 deny     # operator denied; no provider write
curl -fsS http://127.0.0.1:8091/_admin/faults \
  -H 'Authorization: Bearer fake-admin-token' -H 'Content-Type: application/json' \
  --data '{"operation":"create_return","mode":"timeout"}'
```

For the unresolved scenario, restart both processes with fresh database filenames, inject the
`timeout` fault above, then run `receipt_demo ord_1001 approve`. The timeout does
not commit a return; absence is not authoritative proof of failure, so the
receipt stays unresolved and nothing is resent. `commit_then_timeout` instead
creates a return whose authoritative lookup may immediately resolve the intent;
use `timeout` for a reliably unresolved demonstration.
