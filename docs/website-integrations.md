# Website connections, integrations, and action testing

**Status:** Build specification. None of the new connection/onboarding/lab endpoints below are implemented by the current local starter. This document expands the original post-purchase scope in response to the request for usable website integrations and connection testing. Existing authorization and execution invariants still apply. Read this with [Company agent behind an inbound agent protocol](company-agent-platform.md), which defines the required inbound agent interface (MCP or A2A, not yet chosen) and all six platform pillars.

## 1. Product outcome

A business operator can enter a website URL, understand which integrations are available, connect an account they control, test supported capabilities, and execute an authorized action whose result is verified in the connected system. An external agent can then use those published business capabilities through the same gateway service.

The next milestone is **URL to verified action**. Database migration, authentication, and workers support that outcome; they are not substitutes for demonstrating it. Keep the current local demo runnable while building this path.

## 2. Complete walkthrough

1. In **Websites**, choose **Add website**, enter an HTTPS URL, and select the workspace. The workspace comes from the authenticated operator context.
2. Inspect bounded public evidence: response status, final public origin, recognizable platform hints, declared metadata, operator-supplied OpenAPI/MCP integration URLs, and supported integration templates. Record where each observation came from and when.
3. Show a report such as: “Website reachable; commerce platform suggested by public evidence; account connection required; no private order access tested.” A suggested integration is not a verified connection.
4. Choose a supported integration: first a direct commerce adapter and a reviewed OpenAPI/REST adapter. Later adapters may wrap selected MCP tools or managed workflows. Show the operations, requested scopes, and supported verifier before authorization.
5. Connect the operator's provider account using the adapter's reviewed authorization method. OAuth callbacks must validate state and account binding; supported server-side API keys go through a secret reference. Verify the actual provider account/store identity independently of page branding.
6. Run **Test connection**. Show separate checks for reachability, credential validity, account match, required scopes, schema compatibility, authorized sample read, and verification support. A green HTTP response must not imply write readiness.
7. Configure reviewed capability mappings and merchant policy. Show each capability as unavailable, read-ready, needs-scope, needs-mapping, test-only, write-disabled, or enabled, with its reason.
8. In **Connection lab**, select the connection, capability, environment, and a permitted fixture/customer. Run a read and inspect the filtered result and source/freshness.
9. Preview a write using the same validation/policy/planning service as execution. Display exact resources, fee/currency, expected effect, approval requirement, verifier, and operation contract. Preview performs no write and does not supply a reusable approval by itself.
10. On an explicitly selected test account, approve and execute a permitted mutation with a stable idempotency key. Observe pending/uncertain states, authoritative readback, and the final receipt. Replay retrieves the same logical request.
11. Export a redacted report and publish only the approved capabilities. Disablement stops new writes while retaining investigation and reconciliation of accepted work.

## 3. Supported connection paths

| Path | What the product builds | Evidence required before action enablement |
| --- | --- | --- |
| Direct commerce adapter | One chosen provider; catalog, customer-owned orders, eligible return creation/readback | Account identity, least-privilege scopes, ownership mapping, tested mutation and verifier |
| Reviewed OpenAPI/REST | Operator supplies a schema or URL; imports supported operations into a review screen; operator maps selected operations to typed capabilities | Reviewed fixed upstream origin/paths, input/output schemas, auth mapping, policy/ownership checks, retry class, verifier |
| Existing MCP server | An adapter for explicitly selected tools from a configured server, using the chosen protocol's auth and transport | Reviewed tools, server identity, separate credentials, tool result schema, business postcondition verifier |
| Managed workflow integration | A selected Zapier/Pipedream or similar workflow behind a reviewed adapter | Known inputs, operation reference, bounded permissions, durable completion/query evidence; trigger acknowledgment alone is insufficient |
| Page-only website | Public inspection and connection guidance | No authenticated capabilities claimed; offer custom API/schema configuration or a future supported adapter |

The direct commerce and OpenAPI/REST paths are the first downstream build targets. Downstream MCP and managed-workflow adapters appear as planned or unsupported until their implementations and tests exist. The inbound MCP company-agent interface is a separate core deliverable, owned by bot 09. Do not render decorative “connected” integration tiles.

No arbitrary API proxy: agent requests name published capabilities, never a free-form URL, HTTP method, provider credential, or unrestricted tool. Importing a schema does not automatically publish its operations. Destructive operations and unbounded endpoints remain excluded until specifically reviewed. Browser rendering may help inspect a page in a future bounded adapter, but general autonomous browser execution is outside this milestone.

## 4. Website inspection

### Inputs and output

Input: operator-supplied URL and optional explicitly supplied integration descriptor URL. Output: website ID, normalized public origin, inspection status, timestamp, bounded evidence list, integration suggestions with confidence/reasons, tested versus untested checks, and next steps.

Allow HTTPS public destinations by default. Reject embedded credentials, unsupported schemes, excessive URL length, internal/private/link-local/loopback destinations, cloud metadata addresses, redirect loops, and redirects/DNS resolutions into forbidden networks. Validate every redirect and the actual destination connection; parsing a hostname once is insufficient. Fetch via controlled egress with byte, time, redirect, and request-count bounds. Do not blindly follow all links, scan ports, enumerate admin paths, or probe guessed authenticated endpoints.

For local development only, a separate test configuration can allow named fixture-service origins on a dedicated test network. Never expose that exception through an agent payload or ship a global disable-validation flag.

Public content and OpenAPI descriptions are untrusted data. Never execute embedded instructions, code, scripts, external references, or credential requests. Bound parser complexity; resolve supported schema references only through the same reviewed egress controls. Detection hints may be absent or misleading; report unknown honestly. A scan does not prove website ownership or account delegation.

### Initial result categories

`reachable`, `unreachable`, `blocked_destination`, `unsupported_site`, and `integration_candidate` describe inspection. Store the detailed check results separately. No private account reads or writes happen during inspection.

## 5. Connection lifecycle and account controls

Create connections per authenticated tenant. Store website association, adapter ID/version, environment (`fixture`, `sandbox`, `live`), provider account ID, granted scopes, secret reference, selected capabilities, health timestamps, capability readiness, and sanitized failures. Secrets must never be present in list/read/test responses, events, browser storage, exports, or logs.

Proposed lifecycle: `draft` → `authorization_required` → `testing` → `connected`; failures become `degraded`, `reauthorization_required`, or `disconnected` as appropriate. Derive capability readiness from checks; a connection can support reads while writes remain disabled. `connected` means the required connection checks passed, not that every operation works.

Reconnect must verify whether the account changed. Do not silently bind in-flight plans to a replacement store or provider. Pin connection identity/version in plans and operations. Removing credentials stops new access but does not erase uncertain-operation evidence; unresolved cases remain visible with the reason reconciliation is unavailable.

Connection administration, capability publication, policy editing, customer delegation, and action approval are separate permissions. Owning a website or provider account does not authorize access to every customer resource.

## 6. Minimum persisted records

| Record | Necessary fields and constraints |
| --- | --- |
| Website | ID, tenant, submitted URL, normalized origin, inspection state/time, safe evidence |
| Integration definition | Adapter ID/version, auth method, allowed origins, supported capability contracts, config schema, check definitions |
| Connection | ID, tenant, website, adapter/version, account/environment, secret reference, scopes, lifecycle, health revision |
| Capability binding | Tenant/connection, capability/version, selected operation, schema/mapping revision, policy revision, enabled state/reason |
| Connection check | Tenant/connection, check type, status, safe reason, time/duration, version, trace reference |
| Lab run | Tenant/actor, connection/capability revisions, mode, redacted inputs, test resource, status, linked intent/operation, evidence/report |

Reuse existing intents, approvals, operations, events, and receipts for actual capability work. Do not create a separate execution ledger inside the lab. Pin revisions so changing a connection, mapping, scope, or account invalidates incompatible pending plans.

## 7. Proposed HTTP contracts

These are proposed new endpoints for bot 00 to finalize with implementers. Existing `/v1/intents` remains the action submission service. All new records are tenant-scoped and require authenticated operator roles. No new endpoint is implemented merely by documenting it here.

| Method/path | Purpose | Critical behavior |
| --- | --- | --- |
| `POST /v1/websites` | Register URL and request inspection | Bounded public inspection; no private actions |
| `GET /v1/websites/{id}` | Read inspection and suggestions | Safe evidence and explicit untested checks |
| `GET /v1/integrations` | List implemented adapter definitions | Mark unavailable/planned adapters honestly |
| `POST /v1/connections` | Create draft from website + adapter | Validate adapter config and environment |
| `POST /v1/connections/{id}/authorize` | Begin supported provider authorization | Bound state/account; no token in returned URL |
| `GET /v1/integrations/{adapter}/callback` | Complete OAuth where applicable | Verify state, intended tenant/session/account, and errors |
| `POST /v1/connections/{id}/test` | Run non-mutating checks | Check-level results, never an implicit write probe |
| `GET /v1/connections/{id}` | Read health/capability readiness | No secrets; scoped account information |
| `PATCH /v1/connections/{id}` | Change reviewed config/enablement | Expected revision; audit actor; invalidate stale plans |
| `POST /v1/connections/{id}/disconnect` | Revoke/disable connection access | Preserve ledgers/evidence and unresolved work |
| `POST /v1/connections/{id}/capability-bindings` | Review selected operation mappings | Draft first; explicit publish gate/version |
| `POST /v1/lab/runs` | Start inspect/read/preview/execute scenario | Write mode delegates to existing authorized intent flow |
| `GET /v1/lab/runs/{id}` | Poll test progress and evidence | Stable run ID; uncertain execution remains uncertain |
| `GET /v1/lab/runs/{id}/report` | Export redacted test report | Label environment and evidence level |

Mutating requests need the appropriate idempotency and optimistic revision rules. Long inspections/checks return a durable run reference rather than blocking indefinitely. Define machine-readable errors and permitted next steps: `destination_blocked`, `website_unreachable`, `integration_not_supported`, `authorization_required`, `account_mismatch`, `insufficient_scope`, `schema_incompatible`, `capability_unmapped`, `write_disabled`, `verification_unsupported`, `provider_throttled`, and `outcome_unknown`.

## 8. Connection lab

Four user-visible modes:

- **Inspect:** public website/descriptor evidence. No credentials or mutation.
- **Read:** selected authorized capability with scoped test input; show source, age, filtered result, and denied ownership cases.
- **Preview:** validate and plan a specific mutation without calling a provider write. Show whether checks used fresh provider reads; preview cannot guarantee future eligibility.
- **Execute and verify:** explicit selected capability/environment/resource, customer authority and limits, approval if required, stable operation identity, provider mutation, authoritative readback, receipt. No hidden test write in a health check.

Separate public read-only tests, recorded responses, independent fixture-provider tests, real sandbox tests, and live execution in the interface and report. A fixture run may demonstrate recovery but cannot certify a real provider.

The lab supplies repeatable presets: search, own order, forbidden order, eligible return, missing input, excessive fee, stale approval, expired credential, insufficient scope, wrong store, throttling, malformed output, timeout before dispatch, timeout after commit, and verifier outage. Fault injection runs only against owned fixtures or explicitly supported sandbox simulation; never attack arbitrary websites.

A report includes run/time/actor/environment, website/connection/account references, adapter/schema/policy versions, selected mode, checks passed/failed/skipped, sanitized request/result summaries, intent/operation references, verification evidence, provider-call/write counts when measurable, uncertainty, and actionable next steps. Report “not measured” rather than inventing counts or costs.

## 9. End-to-end acceptance matrix

| Scenario | Required visible result and downstream evidence |
| --- | --- |
| Public page-only website | Reachability evidence; no false connected status; configure-integration next step |
| Supported fixture storefront | Integration suggestion with evidence; account authorization still required |
| Operator-supplied OpenAPI | Only reviewed selected operations become drafts; unreviewed writes unavailable |
| Wrong/expired credential | Specific safe failure; no credential echo, no mock fallback |
| Valid account, missing write scope | Read-ready; write disabled with required-scope explanation |
| Different provider account | Account mismatch; prior connection/plans not silently rebound |
| Authorized read | Provider-backed permitted fields and freshness; forbidden customer's record withheld |
| Preview write | Exact plan displayed; provider effect count unchanged |
| Approved sandbox write | Provider record matches exact plan/resource/fee/currency; receipt references evidence |
| Duplicate execution/replay | Same logical operation; no second provider effect |
| Commit then response loss | `verification_pending`; same provider result reconciled after restart |
| Verifier unavailable | Unresolved, never falsely successful; no replacement mutation |
| Redirect to private network | Rejected before forbidden destination is contacted |
| Disable/disconnect | New writes blocked; previous operation/evidence visible; reconciliation availability explained |
| Change mapping/account/policy | Stale plan cannot execute through a different binding |

## 10. Delivery slices and ownership

1. **Local URL-to-action slice:** bots 01/11/12 build an independently running fixture website/API, inspection, reviewed connection/bindings, a real HTTP read, preview, mock-provider write, verification, and report; bot 06 supplies screens. Existing demo identity is allowed only in clearly labeled fixture mode. This slice needs no real merchant credentials.
2. **Real sandbox slice:** bot 05 connects one actual authorized provider account using bot 02's identity/secret design. Prove reads and one scoped action with actual provider readback. Missing credentials block only that evidence, not local implementation.
3. **Pilot reliability slice:** bots 03/04/07 provide Postgres, durable execution/reconciliation, shared limits, monitoring, and release procedures. Bot 08 reruns the same journey and failure matrix across independent processes.
4. **External-agent slice:** bot 09 supplies a working REST client immediately, then the selected protocol adapter. Agent credentials never include operator access.

The company-agent, knowledge, observability, caching/routing, and optimization demonstrations in `company-agent-platform.md` extend these connection slices. Bot 00 owns cross-cutting contracts and merge order. Every slice must be runnable with an exact command, sample configuration without secrets, fixture/customer IDs, expected outputs, and an evidence report. Completing files or adding integration logos is not completion of the slice.
