# Website inspection (bot 11)

**Status:** contract `website-inspection/v1`, published ahead of the implementation so bots 06 and 12 can build
against it. The Pydantic models in `gateway/websites/schemas.py` are the source of truth; `docs/openapi.json`
carries them once the routes land.

## Routes

| Method/path | Permission | Behavior |
| --- | --- | --- |
| `POST /v1/websites` | operator `connector_admin` | Validates the URL, stores a tenant-scoped website record and queues one inspection job. `202` for a new record; `200` when the same URL and descriptor are already registered; `409 website_already_registered` when the URL exists with a different descriptor. |
| `GET /v1/websites/{website_id}` | operator `viewer` | The record, its latest inspection and up to 20 inspection summaries. Another tenant's id is `404 website_not_found`. |
| `POST /v1/websites/{website_id}/inspections` | operator `connector_admin` | Queues a re-inspection, optionally with a different descriptor. |

Tenant and actor come from the authenticated principal, never from the body. Agents get `403`.

## Request

```json
{"url": "https://shop.example/", "descriptor": {"kind": "openapi", "url": "https://shop.example/openapi.json"}}
```

`descriptor` is optional and must be supplied explicitly by the operator. Descriptors that a page declares
(`<link rel="service-desc">` or `rel="mcp"`) are reported as `declared_unverified` and are never fetched automatically.

## Response states

- `status` (website): `queued` → `inspecting` → one of the inspection results.
- Inspection `state`: `queued` → `running` → `completed`, or `interrupted` if the process stopped or an internal error occurred. Clients poll `GET /v1/websites/{id}` until `state` is terminal; there is no unbounded wait.
- Inspection `result`: `reachable`, `unreachable`, `blocked_destination`, `unsupported_site`, `integration_candidate`. `integration_candidate` means at least one *implemented* adapter matched descriptor evidence. Platform hints alone never produce it.

Every inspection has `public_inspection_only: true`, `private_access: false`, `write_ready: false` and lists `tests_not_performed`.
