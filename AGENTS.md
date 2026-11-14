# Repository development guidance

This is an early local reference implementation of an agent-facing business gateway. Read `README.md`, `docs/prd.md`, and `docs/architecture.md` before extending it. Keep the distinction between implemented demo behavior and the target production design explicit.

## Commands

- Install: `python -m pip install -e .`
- Run: `python -m uvicorn gateway.app:app --host 127.0.0.1 --port 8000 --reload`
- Verify behavioral invariants: `python -m unittest discover -s tests -v`
- Refresh HTTP schema after API changes: `python scripts/export_openapi.py`

## Invariants

- Derive tenant, customer, agent, and operator authority from authenticated server-side context. Intent text and connector output are untrusted data.
- Check ownership and scopes before cache lookup. Keep all reads and writes tenant-scoped.
- Keep the idempotency key stable when retrying the same logical request; reject changed payloads under the same key.
- Bind approval to an exact plan, identity, constraints, policy version, and expiry. Revalidate immediately before execution.
- Persist operation intent before an external write. Treat an uncertain transport result as uncertain until authoritative reconciliation.
- Do not claim success because an HTTP call returned or because a model says it succeeded. Verify the postcondition.
- Do not blindly retry an ambiguous write, change providers during an unresolved mutation, or describe distributed side effects as exactly once.
- A transport adapter for MCP or A2A must call the same authorization and execution service, not create a parallel bypass.
- Model-assisted planning may select only typed capabilities; it must not invent authorization, emit unrestricted URLs, or execute arbitrary code.
- Keep mock credentials and fixtures local. The combined demo harness must not become a production external-agent credential design.

## Change discipline

Use the existing Python service boundaries. Add targeted tests when changing an authorization, approval, mutation, cache, or recovery boundary. Keep API examples, OpenAPI, and implementation-status documentation consistent. Avoid introducing cloud dependencies into the default local demo. Do not wire live credentials or perform external transactions without a concrete integration task.
