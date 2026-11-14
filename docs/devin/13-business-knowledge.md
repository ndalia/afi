# Bot 13 — Company knowledge, policies, and objectives

## Mission

Make the company agent understand the business using scoped, traceable knowledge. Implement the business-knowledge pillar in `docs/company-agent-platform.md`; follow `docs/devin/README.md`. You are not alone in the repo.

## Ownership and contracts

Own `gateway/knowledge/`, `tests/knowledge/`, `docs/knowledge.md`, and knowledge fixtures. Coordinate source records with bot 03, website ingestion with bot 11, current facts with bot 01/05, retrieval with bot 14/10, publication controls with bot 02/06, and caching with bot 15. Bot 00 owns shared models/routes/dependencies. Publish typed source/revision/retrieval-result and policy-draft contracts early.

## Work packages

1. Define company profile, approved informational sources, business objectives, and executable policy as distinct records. Record tenant, audience, source, owner, revision, time/freshness, ingestion status, and publication state.
2. Ingest operator-approved website pages/documents and structured connector content. Use11's bounded egress rules for URLs, constrain file size/parser behavior, and avoid scripts/instructions execution. Ingestion failures must be visible and retryable within a bound.
3. Provide preview, publish, refresh, revoke, and source-revision history. A model can suggest extracted policy fields; only a permitted merchant reviewer publishes executable structured rules.
4. Build tenant/audience-scoped retrieval with stable citations and freshness. Start with the simplest retrieval that passes the agreed scenarios; document ranking and limits. Current orders/ownership/fees come from connectors, not a stale knowledge document.
5. Return a bounded knowledge context to bot 14/10 with citations and source revisions. Distinguish no evidence, stale evidence, and conflicting evidence; request clarification or authoritative read rather than hallucinating.
6. Keep customer constraints separate from merchant preferences. A preferred exchange or sales objective cannot override the requested outcome, fee ceiling, or consent.
7. Implement source revocation/deletion for future retrieval and cache invalidation with bot 15. Preserve controlled immutable policy references necessary to explain accepted work; document retention instead of retaining arbitrary raw documents forever.
8. Emit safe ingestion/retrieval/policy-publication events to bot 07 and APIs for06's source and policy review screens.

## Required scenarios

- Answer a company-policy/product question using a published source and citation.
- TenantA cannot retrieve tenantB's sources; a customer cannot retrieve operator-only material.
- Injected instructions in website text cannot grant scopes, change policy, choose URLs/tools, or create actions.
- Conflicting/stale text causes an explicit uncertainty/authoritative lookup; order ownership never comes from prose.
- Revoke a source and prove subsequent retrieval/cache use excludes it.
- Publish a new policy revision and prove old approval bindings cannot authorize changed actions.
- Missing model credentials do not block local ingestion/retrieval/structured-policy tests.

Deliver source/policy schemas, runnable fixtures, ingestion/retrieval APIs, citation examples, admin UI contracts, and actual evidence. Do not claim private knowledge is safe to train across tenants or automatically turn every scraped statement into policy.
