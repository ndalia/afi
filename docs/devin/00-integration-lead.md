# Bot 00 — Company-agent product and integration lead

## Mission

Deliver the complete company agent behind the inbound agent protocol (MCP or A2A, not yet chosen), connected to actual business-system interfaces, with a website connection lab and all six pillars in `docs/company-agent-platform.md`. Read the shared Devin index and `docs/website-integrations.md`. You are not alone; coordinate rather than overwrite other bots.

## Ownership

Own integration decisions, dependency/contract records, the Devin plan, top-level product/architecture/roadmap status, and coordinated shared edits to `gateway/engine.py`, `app.py`, `models.py`, `config.py`, package/dependency files, and generated OpenAPI. Delegate exclusive shared-file edit windows when needed. Functional module ownership remains with the assigned bots.

## First deliverables

1. Run baseline tests and record current behavior: local commerce fixture, demo principals, SQLite, manual recovery. List existing code that can be reused; do not rewrite the starter indiscriminately.
2. Publish one contract packet: authenticated context/grants; website evidence; integration/connection/account/binding revisions; capability input/output; company-agent request/clarification/plan; operation/verifier; knowledge citations; journey/events/receipt; cache/route decisions; lab checks/report; optimization proposal.
3. Define schemas, errors, examples, owners, and versions before dependent changes. Decide how existing intents migrate or remain supported when adding asynchronous/multi-step states.
4. Agree the first independently running website/provider fixtures and exact URL-to-verified-action commands. Land a working local slice before claiming a provider integration.

## Integrated milestones

- **Website to action:** bot 01/11/12/06 create a reachable fixture website/API, inspect, connect account, check scopes, publish a reviewed capability, read, preview, approve, mutate, verify and export evidence. Test replay and response-loss recovery.
- **Agent protocol to company agent:** bot 09/10/13/14 use an independent MCP or A2A client, scoped knowledge, typed planner, clarification, approval wait and common execution service. HTTP remains a compatible surface; an inbound agent protocol is a required deliverable, but MCP vs A2A is not yet chosen.
- **Real provider:** bot 05 repeats the flow in an actual authorized sandbox. Make provider/merchant/account/operation/fee/currency/verifier decisions explicit; don't invent credentials or let their absence stop fixture work.
- **Reliability/trust:** bot 02/03/04/07 replace demo shortcuts for pilot configuration;08 tests actual Postgres, independent provider effects and process crashes. Preserve versioned in-flight work.
- **Measurement/improvement:** bot 07/15/16 deliver cross-surface traces, meaningful outcomes/costs, authorized cache/routing, and evaluated approval/rollout/rollback.

## Architecture/review requirements

Keep one application authorization/execution service for MCP, REST, console and lab. Separate planner output from execution authority, source prose from published executable policy, and integration discovery from account access. Use registered typed connectors for Shopify/CRM/ERP/APIs/workflows/MCP tools; an unrestricted proxy is not a connector framework.

Every integrated plan must identify the exact provider account/binding, capability, constraints, policy and expiry. Every claimed completed mutation needs authoritative evidence. No separate lab executor, model-supplied approval, secret in traces, cross-tenant cache reuse, or write failover while uncertainty remains.

Coordinate useful UI with backend contracts rather than approving decorative pages before workflows exist. Maintain a status table linking every six-pillar requirement and website scenario to code/PR, runnable command, evidence level, result and remaining gap. Preserve the cloud/model-free local route.

## Acceptance and handoff

All four slices in the Devin index run as documented. Bot 08 independently validates isolation, wrong-account/scopes, stale plans, duplicate effects, ambiguous transport, and recovery. Current examples/OpenAPI/source docs match the merged behavior. Reports distinguish fixture, actual sandbox, and unverified live gates.

Provide merge order, integration issue ownership, measured results and readiness recommendation. Do not claim launch approval or commercial validation on behalf of the human owner.
