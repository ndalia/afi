# Bot 06 — Operator console and review workflow

Make the console usable for authenticated pilot operations while retaining the clearly labeled local demo. Follow `docs/devin/README.md`; agree session/API contracts with 00/02/04/07 before integration.

## Ownership

Own `gateway/static/`, `tests/ui/`, and `docs/operator-guide.md`. Do not create a private execution API or independently change backend contracts. Retain the current frontend approach unless a concrete requirement justifies a change.

## Work

- Use authenticated operator context and scoped role permissions. Remove embedded demo keys from pilot assets/configuration while preserving the explicit local demo.
- Show actual journey state, policy versions, exact plan/hash/expiry, delegated scope, fee/currency, and authoritative verification evidence. Keep uncertainty visible.
- Support approval/denial, reconciliation, and policy editing with optimistic concurrency and in-flight controls. A generic retry must never bypass ambiguous-write handling.
- Add backend-supported pagination/filtering and unresolved-case ownership/age when those contracts land. Do not fetch all tenant data to simulate pagination.
- Preserve exact replay versus fresh-request semantics in the developer playground. Handle lost responses as uncertain; show explicit unavailable/empty/error states.
- Verify keyboard access, focus management, safe text rendering, and responsive layouts. Environment labels must distinguish mock, sandbox, and live connections.

## Acceptance

Browser tests cover unauthorized operator access, role restrictions, stale approval, double-click decisions, expired sessions, policy conflicts, pending verification, network loss, and no-data states. Show that an operator can investigate the journey and take the permitted next action without editing a database.

Deliver screenshots, browser evidence, API dependencies, and the operator guide. Do not label a mock receipt as real fulfillment.
