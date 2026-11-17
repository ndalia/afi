# Prototype: onboard a company from its OpenAPI spec

**Status: prototype for viewing.** It is a standalone page; it is not mounted in the gateway
app, changes no gateway route, and calls only local services.

```bash
python -m gateway.onboarding   # then open http://127.0.0.1:8010/
```

That starts the fake commerce provider (`gateway/commerce/fake_provider.py`) on port 8100 with a
temporary database, seeds one return under the operation key `op_onboarding_demo_1002`, and
serves the page.

## What it does

1. **Spec in.** The operator pastes or uploads an OpenAPI 3 document (JSON; YAML when PyYAML is
   installed). Two examples are included under `examples/openapi/`: the fake provider's own spec
   and a fictional "Acme Outfitters" API with a different shape.
2. **Proposal.** `gateway/onboarding/spec.py` matches endpoints to the routes the `http`
   connector calls (order lookup, return creation, return lookup by operation key, order
   evidence, product search). Each route is *ready* (the exact shape under one base URL),
   *needs adapter* (same purpose, another shape: put an adapter route, such as a
   Zapier/Pipedream flow, in front of it), *partial* (for example a return lookup by the
   provider's own id instead of our key) or *missing*. It proposes a `CompanyProfile` that
   binds only the ready read capabilities.
3. **Confirmation.** Nothing runs until the operator confirms the bindings. `lookup_by_operation`
   is used only if the operator confirms it separately.
4. **Check.** `gateway/onboarding/check.py` binds the confirmed profile with
   `TenantConnectors.from_profile`, reads an order through `reader("orders.track")`, re-checks
   ownership (another customer gets the same "not found" as a missing order), looks returns up
   through `pinned_verifier` (the reconciliation path), and shows that binding `returns.create`
   as proposed is refused by the registry.

## Write safety

- A proposal never includes `returns.create`, a write role or a write binding, and always
  proposes `idempotent_writes: false`, even when the spec documents an `Idempotency-Key`
  header. A spec cannot prove a guarantee; the write-enablement gate in
  [`connectors/README.md`](connectors/README.md) still applies.
- `absence_authoritative_after_seconds` is never proposed, so "not found" never proves that a
  write did not commit and an ambiguous write stays unresolved.
- The check endpoint refuses profiles with `returns.create`, a write role,
  `idempotent_writes: true`, an unconfirmed binding or a non-loopback `base_url`. It never calls
  `create_return`. The kill switch and operation keys are untouched because no write path runs.

## Not done

- Persisting a confirmed profile into `GATEWAY_COMPANY_CONFIG`, or a console page for it, needs
  shared files (`gateway/app.py`, `gateway/static/`) and is left for their holders.
- Endpoint matching uses path and operation-name heuristics; request and response schemas are
  not compared with the contract records.
- The page file is read from the source tree, so the prototype runs from a checkout
  (`pip install -e .`), not a built wheel.
