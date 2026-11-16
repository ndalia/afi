# Operator console guide

## Operation receipts

The journey detail includes a read-only plain-language receipt. Operators with
viewer permission can also fetch `GET /v1/intents/{intent_id}/receipt`. See
[receipt prototype and fake-provider commands](operation-receipts.md).

The console at `/` is the business operator's view of the gateway: what agents asked for, what policy decided, what needs a human, and what was verified. It is part of the **local demo**. All data, credentials and connector effects are fixtures; a "Verified" receipt in local mode comes from the mock commerce connector, not real fulfillment.

## Sign in

The console embeds no credentials. Each browser tab signs in on its own and keeps the credentials in `sessionStorage` until the tab closes or you choose **Sign out**.

| Field | Required | Used for |
|---|---|---|
| Operator credential | Yes | Journeys, approvals, verification, metrics, policies |
| Agent credential | No | Only the Intent playground, which submits intents as an agent |

The console checks the operator credential with `GET /v1/metrics` and an agent credential with `GET /v1/capabilities` before it opens. An unknown credential, or an agent credential in the operator field, is refused on the sign-in screen and no tenant data is loaded. If the gateway later answers `401` to an operator call (expired or revoked), the console clears the stored credential and returns to sign-in.

**Local demo:** when `gateway/static/demo.js` is served, the sign-in screen also offers **Use local demo credentials** (the public fixtures in `gateway/auth.py`, including a second-tenant agent for isolation tests). The gateway serves `demo.js` only when `GATEWAY_DEMO` is true; otherwise `/static/demo.js` returns 404 and the option is hidden.

## Daily work

1. **Overview** shows totals, cases awaiting approval and writes that need verification.
2. **Approvals** lists plans awaiting a decision. **Review execution plan** opens the exact stored plan, its `plan_hash`, policy version, constraints and expiry. **Approve and execute** or **Deny** sends that hash. If the plan expired, the policy changed, or another operator decided first, the gateway refuses and the dialog reloads the journey so you see its real status.
3. **Needs verification** means the connector result was uncertain. **Verify source result** reads the provider by the server-issued operation key. It never repeats the write. Do not create a replacement request while a journey is in this state.
4. **Agent journeys** lists every journey for your tenant with its timeline, result and receipt.
5. **Company setup** shows the company profile the gateway runs this tenant on: environment (**Mock**, **Sandbox** or **Live**), currency, policy version, which of the company's systems serve each capability, and each system's status (**Configured**, **Missing credentials**, **Disabled**). A capability whose systems are not all configured is marked *Waiting on* them. The page never shows connector settings, URLs or credential references; the gateway does not send them. The workspace name and the sidebar environment card follow the profile.
6. **Business policies** edits the return window, fee and approval rule. Saving sends the version you loaded. If someone else saved first, the console reports the conflict and reloads the current policy for you to re-apply.

If a decision or submit response is lost in transit, the console says the action *may have been applied* and reloads the journey. For playground submits, **Replay** resends the original request with its original idempotency key.

## API dependencies

| Console area | Endpoint | Role |
|---|---|---|
| Sign-in check | `GET /v1/metrics`, `GET /v1/capabilities` | operator, agent |
| Journeys, approvals | `GET /v1/intents`, `GET /v1/intents/{id}` | operator |
| Decisions | `POST /v1/intents/{id}/approval`, `POST /v1/intents/{id}/reconcile` | operator |
| Company setup | `GET /v1/workspace` | operator |
| Policies | `GET /v1/policies`, `PATCH /v1/policies` (optimistic `version`) | operator |
| Write kill switch | `GET /v1/controls/writes`, `PUT /v1/controls/writes` | operator |
| Playground | `POST /v1/intents` with `Idempotency-Key` | agent |

Company setup reads `GET /v1/workspace` from the company profiles ([#14](https://github.com/ndalia/afi/pull/14)). A tenant with no profile shows *No company profile yet*; any other failure shows *Company setup unavailable* and the rest of the console works as before. Pending contracts: server-side pagination, filtering and case ownership. Until those merge, the console shows a single demo workspace.

Operator roles: after sign-in the console reads `GET /v1/session` and shows the session's permissions under the operator name. It refreshes them on every load, because the gateway decides them. A `viewer` reads every page and opens journeys, but sees no Approve, Deny or Verify buttons; the dialog says these need `reviewer`. A `reviewer` can approve, deny and reconcile. The policy form is read-only without `policy_editor`. A `permission_required` 403 that arrives anyway, for example after a permission is revoked mid-session, is shown in place and changes nothing. Local demo keys: `demo-viewer-key` (viewer), `demo-reviewer-key` (viewer and reviewer) and `demo-operator-key` (every permission).

## Open decisions (not invented here)

- Identity provider and how operators obtain credentials in a pilot (SSO, short-lived tokens). The current paste-a-credential sign-in is a stand-in.
- Session lifetime and idle timeout for operators.
