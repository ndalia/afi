"use strict";

/* Credentials are entered per tab and kept in sessionStorage; none are embedded here.
   The optional static/demo.js (local demo only) provides public fixture credentials. */
const SESSION_KEY = "afi.console.session";
const SIGN_OUT_MESSAGE_KEY = "afi.console.signed-out";
const IDENTITY_HINT = "The gateway resolves identity from the bearer token. This form cannot select a customer ID.";
const STATUS_LABELS = {
  succeeded: "Verified",
  pending_approval: "Awaiting approval",
  verification_pending: "Needs verification",
  needs_input: "Needs input",
  denied: "Denied",
  failed: "Failed",
};
const CAPABILITY_LABELS = {
  "products.search": "Find a product",
  "orders.track": "Track an order",
  "returns.create": "Start a return",
};
const PAGE_LABELS = { overview: "Overview", playground: "Intent playground", journeys: "Agent journeys", approvals: "Approvals", policies: "Business policies", workspace: "Company setup", websites: "Public website test", chat: "Stripe agent chat" };
const ENVIRONMENTS = {
  mock: { label: "Mock", sidebar: "Local development", detail: "Fixture data. No real orders, refunds or messages." },
  sandbox: { label: "Sandbox", sidebar: "Sandbox", detail: "Provider test accounts. No real customers or money." },
  live: { label: "Live", sidebar: "Live", detail: "Actions reach real customers and orders." },
};
const CONNECTOR_KINDS = { demo: "Local demo fixture", http: "Company HTTP API" };
const CONNECTOR_STATUS = {
  configured: "Configured",
  missing_credentials: "Missing credentials",
  disabled: "Disabled",
};
const PRESETS = {
  search: { capability: "products.search", input: { query: "serum" }, title: "Find a serum", note: "Submit a search, generate a new key, then submit it again to exercise the read cache. Replay preserves the original intent." },
  track: { capability: "orders.track", input: (agent) => ({ order_id: agent.orderId }), title: "Track an order", note: "Each identity can read its own order. The gateway checks ownership before returning or caching its status." },
  return: { capability: "returns.create", input: (agent) => ({ order_id: agent.orderId, reason: "Wrong item" }), title: "Approve a return", note: "With the default policy, an eligible return pauses for approval. Open the journey and approve the exact plan as the operator." },
  expired: { capability: "returns.create", input: { order_id: "ord_1002", reason: "Wrong item" }, title: "Outside the return window", note: "Under the default 30-day return policy, this older order is denied. Changing the policy may change the result." },
  ownership: { capability: "orders.track", input: { order_id: "ord_1003" }, title: "Another customer's order", note: "This order belongs to another customer in the same tenant. Alice's token must not authorize access." },
  missing: { capability: "returns.create", input: {}, title: "Missing return details", note: "The gateway names the required fields instead of guessing. Add the missing details and use a new key to submit the corrected request." },
  timeout: { capability: "returns.create", input: { order_id: "ord_1004", reason: "Wrong item" }, title: "A write with a lost response", note: "On its first write, the mock connector commits a return and simulates a timeout. After approval, verify the source result to complete the journey without another write." },
};

const state = { intents: null, intentsError: null, metrics: null, policy: null, workspace: null, workspaceProblem: null, capabilities: {}, lastRequest: null, lastResult: null, selected: null, selectedCanManage: false, loading: false, busy: false, profile: null, session: null };
const $ = (id) => document.getElementById(id);

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function statusBadge(status) {
  const known = Object.prototype.hasOwnProperty.call(STATUS_LABELS, status);
  return element("span", `status-badge status-${known ? status : "unknown"}`, known ? STATUS_LABELS[status] : status || "Unknown");
}

function readableDate(value, full = false) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleString(undefined, full
    ? { month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit" }
    : { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}

function shortID(id) { return id && id.length > 21 ? `${id.slice(0, 11)}…${id.slice(-6)}` : id || "—"; }
function json(value) { return JSON.stringify(value, null, 2); }
function newKey() { $("idempotency-key").value = globalThis.crypto?.randomUUID?.() || `demo-${Date.now()}-${Math.random().toString(36).slice(2)}`; }

function feedback(message, error = false) {
  $("feedback-text").textContent = message;
  $("feedback").classList.toggle("error", error);
  $("feedback").hidden = false;
  $("screen-reader-message").textContent = message;
}

const PERMISSION_LABELS = { viewer: "Viewer", reviewer: "Reviewer", policy_editor: "Policy editor", connector_admin: "Connector admin" };

function can(permission) { return Boolean(state.session?.operator.permissions?.includes(permission)); }

function permissionSummary(permissions = []) {
  const known = Object.keys(PERMISSION_LABELS).filter((permission) => permissions.includes(permission)).map((permission) => PERMISSION_LABELS[permission]);
  return known.length ? known.join(" · ") : "No console permissions";
}

function apiError(body, response) {
  const detail = body?.detail ?? body?.error ?? body;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((item) => `${(item.loc || []).join(".")}: ${item.msg || "Invalid value"}`).join("; ");
  if (detail && typeof detail === "object") {
    if (Array.isArray(detail.errors)) return detail.errors.map((item) => `${(item.loc || []).join(".")}: ${item.msg || "Invalid value"}`).join("; ");
    return detail.message || detail.code || `Request failed (${response.status}).`;
  }
  return `Request failed (${response.status}).`;
}

async function api(path, { role = "operator", profile = state.profile, method = "GET", body, key, includeResponse = false } = {}) {
  const token = role === "operator" ? state.session?.operator.token : state.session?.agents[profile]?.token;
  if (!token) throw new Error(role === "operator" ? "Sign in to continue." : "Sign in with an agent credential to use the playground.");
  const headers = { Authorization: `Bearer ${token}`, Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (key) headers["Idempotency-Key"] = key;
  let response;
  try {
    response = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body), credentials: "omit" });
  } catch {
    const error = new Error(method !== "POST"
      ? "The gateway could not be reached. Check that the local server is running, then refresh."
      : path === "/v1/console-chat/messages"
        ? "The chat response was not received. Retry when the current answer has finished."
        : path === "/v1/intents"
        ? "The response could not be received; the request may have been accepted. Replay the last request with its original key to check. Do not create a replacement write."
        : "The response could not be received; the action may have been applied. Check the journey's current status before acting again.");
    error.uncertain = method === "POST";
    throw error;
  }
  let data = null;
  try { data = await response.json(); } catch { /* The status still gives useful context. */ }
  if (!response.ok) {
    let message = apiError(data, response);
    if (response.status === 429 && response.headers.get("Retry-After")) message += ` Retry in ${response.headers.get("Retry-After")} seconds.`;
    const error = new Error(message);
    error.status = response.status;
    error.data = data;
    if (response.status === 401 && role === "operator" && state.session?.operator.token === token) {
      signOut("Your session has expired or the credential was revoked. Sign in again.");
    }
    throw error;
  }
  if (!data || typeof data !== "object") throw new Error("The gateway returned an empty or invalid response. Refresh to retry.");
  return includeResponse ? { data, headers: response.headers } : data;
}

function connection(online) {
  const node = $("connection");
  node.className = `connection ${online ? "online" : "offline"}`;
  node.replaceChildren(element("span"), document.createTextNode(online ? "Gateway connected" : "Gateway unavailable"));
}

async function loadData({ silent = false, fillPolicy = false } = {}) {
  if (state.loading || !state.session) return;
  state.loading = true;
  $("refresh-button").disabled = true;
  try {
    const [session, workspace, ...results] = await Promise.allSettled([api("/v1/session"), api("/v1/workspace"), api("/v1/intents"), api("/v1/metrics"), api("/v1/policies")]);
    if (!state.session) return;
    if (session.status === "fulfilled") applyOperatorSession(session.value);
    state.workspace = workspace.status === "fulfilled" ? workspace.value : null;
    state.workspaceProblem = workspace.status === "fulfilled" ? null : workspaceProblem(workspace.reason);
    state.intents = results[0].status === "fulfilled" && Array.isArray(results[0].value?.items) ? results[0].value.items : null;
    state.intentsError = state.intents === null ? "Journeys could not be loaded. Refresh the workspace to retry." : null;
    state.metrics = results[1].status === "fulfilled" ? results[1].value : null;
    state.policy = results[2].status === "fulfilled" ? results[2].value : null;
    renderPolicyAccess();
    if (results[2].status === "fulfilled") {
      state.policy = results[2].value;
      if (fillPolicy || !$("policy-form").dataset.loaded) fillPolicyForm();
    }
    const failures = [session, ...results].filter((result) => result.status === "rejected");
    if (!state.session) return;
    connection(failures.length === 0 && !state.intentsError);
    renderWorkspace();
    renderCompany();
    if (failures.length && !silent) feedback(failures[0].reason.message, true);
  } finally {
    state.loading = false;
    $("refresh-button").disabled = false;
  }
}

function renderWorkspace() {
  const metrics = state.metrics;
  if (metrics) {
    $("metric-total").textContent = String(metrics.total_intents ?? "—");
    $("metric-successful").textContent = String(metrics.successful_intents ?? "—");
    $("metric-approvals").textContent = String(metrics.pending_approvals ?? "—");
    $("metric-unverified").textContent = String(metrics.verification_pending ?? "—");
    $("control-cache").textContent = String(metrics.cache_hits ?? "—");
    $("control-writes").textContent = String(metrics.connector_writes ?? "—");
    $("control-unknown").textContent = String(metrics.operations_unresolved ?? "—");
  } else {
    for (const id of ["metric-total", "metric-successful", "metric-approvals", "metric-unverified", "control-cache", "control-writes", "control-unknown"]) $(id).textContent = "Unavailable";
  }
  if (state.policy) {
    $("control-policy").textContent = `v${state.policy.version}`;
    $("policy-version-pill").textContent = `Policy version ${state.policy.version}`;
    $("return-approval-tag").textContent = state.policy.require_return_approval ? "Approval required" : "Automatic execution";
    $("return-approval-tag").classList.toggle("amber-tag", Boolean(state.policy.require_return_approval));
  } else {
    $("control-policy").textContent = "Unavailable";
    $("policy-version-pill").textContent = "Policy unavailable";
    $("return-approval-tag").textContent = "Policy unavailable";
  }
  const pending = (state.intents || []).filter((intent) => intent.status === "pending_approval");
  const recovery = (state.intents || []).filter((intent) => intent.status === "verification_pending");
  $("nav-approval-count").textContent = String(pending.length);
  $("nav-approval-count").hidden = pending.length === 0;
  $("approval-list-count").textContent = state.intents ? String(pending.length) : "—";
  $("recovery-list-count").textContent = state.intents ? String(recovery.length) : "—";
  const sorted = [...(state.intents || [])].sort((a, b) => new Date(b.created_at) - new Date(a.created_at));
  renderTable($("recent-journeys"), sorted.slice(0, 5), true);
  renderJourneySearch();
  renderReviewList($("approval-list"), pending, false);
  renderReviewList($("recovery-list"), recovery, true);
}

function workspaceProblem(error) {
  if (error.status === 404 && error.data?.detail?.code === "workspace_not_configured") {
    return { title: "No company profile yet", copy: "This tenant has no company profile. Add one to the gateway's company configuration (GATEWAY_COMPANY_CONFIG), then refresh." };
  }
  if (error.status === 403) return { title: "Company setup unavailable for your role", copy: error.message };
  return { title: "Company setup unavailable", copy: `${error.message} Refresh to retry.` };
}

function renderCompany() {
  const content = $("workspace-content");
  const workspace = state.workspace;
  const environment = ENVIRONMENTS[workspace?.environment];
  const pill = $("workspace-environment-pill");
  pill.className = `environment-pill${environment ? ` environment-${workspace.environment}` : ""}`;
  pill.textContent = environment ? `${environment.label} environment` : "Environment unknown";
  if (workspace) {
    $("workspace-name").textContent = workspace.display_name;
    $("workspace-monogram").textContent = workspace.display_name.trim().charAt(0).toUpperCase() || "·";
  }
  $("environment-card").className = `environment${environment ? ` environment-${workspace.environment}` : ""}`;
  if (environment) {
    $("environment-name").textContent = environment.sidebar;
    $("environment-detail").textContent = environment.detail;
  }
  if (!workspace) {
    content.replaceChildren(element("section", "panel", ""));
    content.firstChild.append(emptyState(state.workspaceProblem?.title || "Loading company setup", state.workspaceProblem?.copy || "", { symbol: "◇" }));
    return;
  }

  const profile = element("section", "panel");
  const heading = element("div", "panel-heading");
  const title = element("div");
  title.append(element("p", "eyebrow", "Company profile"), element("h2", "", workspace.display_name));
  heading.append(title, element("span", "small-badge", workspace.tenant_id));
  const facts = element("div", "control-grid");
  for (const [label, value] of [["Environment", environment?.label || workspace.environment], ["Currency", workspace.currency], ["Policy version", `v${workspace.policy_version}`], ["Connectors", String(workspace.connectors.length)]]) {
    const fact = element("div");
    fact.append(element("span", "control-label", label), element("strong", "", value));
    facts.append(fact);
  }
  profile.append(heading, facts);
  if (environment) profile.append(element("p", `environment-notice environment-${workspace.environment}`, environment.detail));

  const capabilities = element("section", "panel");
  const capabilityHeading = element("div", "panel-heading");
  const capabilityTitle = element("div");
  capabilityTitle.append(element("h2", "", "Capabilities"), element("p", "", "What agents can ask this company for, and the systems that serve it."));
  capabilityHeading.append(capabilityTitle, element("span", "small-badge", `${workspace.capabilities.length} enabled`));
  capabilities.append(capabilityHeading);
  if (!workspace.capabilities.length) {
    capabilities.append(emptyState("No capabilities enabled", "Agents can't request anything from this company until its profile enables a capability.", { symbol: "◇" }));
  }
  for (const capability of workspace.capabilities) {
    const serving = workspace.connectors.filter((connector) => connector.capabilities.includes(capability));
    const blocked = serving.filter((connector) => connector.status !== "configured");
    const row = element("div", "capability-card");
    const body = element("div");
    body.append(element("h3", "", CAPABILITY_LABELS[capability] || capability), element("p", "table-secondary", capability));
    const servedBy = serving.length ? `Served by ${serving.map((connector) => connector.provider).join(", ")}` : "No connector serves this capability";
    body.append(element("p", "", servedBy));
    const ready = serving.length > 0 && blocked.length === 0;
    const tag = element("span", `mini-tag${ready ? "" : " amber-tag"}`, ready ? "Connectors configured" : blocked.length ? `Waiting on ${blocked.map((connector) => connector.provider).join(", ")}` : "Not connected");
    body.append(tag);
    row.append(body);
    capabilities.append(row);
  }

  const connectors = element("section", "panel");
  const connectorHeading = element("div", "panel-heading");
  const connectorTitle = element("div");
  connectorTitle.append(element("h2", "", "Connected systems"), element("p", "", "Credentials are held by the gateway and never shown here."));
  connectorHeading.append(connectorTitle);
  connectors.append(connectorHeading);
  if (!workspace.connectors.length) {
    connectors.append(emptyState("No systems connected", "Add a connector to the company profile to serve a capability.", { symbol: "◇" }));
  } else {
    const scroll = element("div", "table-scroll");
    const table = element("table");
    const head = element("thead");
    const headRow = element("tr");
    for (const text of ["System", "Kind", "Roles", "Capabilities", "Status"]) headRow.append(element("th", "", text));
    head.append(headRow);
    const rows = element("tbody");
    for (const connector of workspace.connectors) {
      const row = element("tr");
      const system = element("td");
      system.append(element("strong", "", connector.provider), element("span", "table-secondary", connector.id));
      row.append(system, element("td", "", CONNECTOR_KINDS[connector.kind] || connector.kind), element("td", "", connector.roles.join(", ")),
        element("td", "", connector.capabilities.map((id) => CAPABILITY_LABELS[id] || id).join(", ") || "—"));
      const status = element("td");
      status.append(element("span", `status-badge connector-${CONNECTOR_STATUS[connector.status] ? connector.status : "unknown"}`, CONNECTOR_STATUS[connector.status] || connector.status));
      row.append(status);
      rows.append(row);
    }
    table.append(head, rows);
    scroll.append(table);
    connectors.append(scroll);
  }
  const layout = element("div", "workspace-grid");
  layout.append(profile, capabilities, connectors);
  content.replaceChildren(layout);
}

function emptyState(title, copy, { buttonText, onClick, symbol = "↗" } = {}) {
  const container = element("div", "empty-state");
  const icon = element("span", "empty-symbol", symbol);
  icon.setAttribute("aria-hidden", "true");
  container.append(icon, element("h3", "", title), element("p", "", copy));
  if (buttonText && onClick) {
    const button = element("button", "button secondary", buttonText);
    button.type = "button";
    button.addEventListener("click", onClick);
    container.append(button);
  }
  return container;
}

function renderTable(container, intents, recent = false) {
  container.replaceChildren();
  if (state.intentsError) {
    container.append(emptyState("Journeys unavailable", state.intentsError));
    return;
  }
  if (!intents.length) {
    const filtering = !recent && ($("journey-search").value || $("status-filter").value !== "all");
    container.append(emptyState(filtering ? "No matching journeys" : "Your first journey starts here", filtering ? "Try another search or status filter." : "Submit a structured intent and follow every policy check, approval, and verified result.", filtering ? {} : { buttonText: "Open playground →", onClick: () => go("playground") }));
    return;
  }
  const wrapper = element("div", "table-scroll");
  const table = element("table");
  const header = element("thead");
  const headerRow = element("tr");
  for (const text of ["Intent", "Outcome", "Created", ""]) {
    const th = element("th", "", text);
    th.scope = "col";
    if (!text) { th.textContent = "Details"; th.className = "sr-only"; }
    headerRow.append(th);
  }
  header.append(headerRow);
  const body = element("tbody");
  for (const intent of intents) {
    const row = element("tr");
    const identity = element("td");
    const link = element("button", "table-link", CAPABILITY_LABELS[intent.capability] || intent.capability);
    link.type = "button";
    link.addEventListener("click", () => showJourney(intent));
    identity.append(link, element("span", "table-secondary", shortID(intent.id)));
    const status = element("td");
    status.append(statusBadge(intent.status));
    const created = element("td", "table-time", readableDate(intent.created_at));
    const action = element("td");
    const button = element("button", "row-arrow", "↗");
    button.type = "button";
    button.setAttribute("aria-label", `Inspect intent ${intent.id}`);
    button.addEventListener("click", () => showJourney(intent));
    action.append(button);
    row.append(identity, status, created, action);
    body.append(row);
  }
  table.append(header, body);
  wrapper.append(table);
  container.append(wrapper);
}

function renderJourneySearch() {
  const term = $("journey-search").value.trim().toLowerCase();
  const status = $("status-filter").value;
  const intents = (state.intents || []).filter((intent) => (status === "all" || intent.status === status) && (!term || `${intent.id} ${intent.capability} ${CAPABILITY_LABELS[intent.capability] || ""}`.toLowerCase().includes(term))).sort((a, b) => new Date(b.created_at) - new Date(a.created_at));
  $("journey-count").textContent = state.intentsError ? "Unavailable" : `${intents.length} ${intents.length === 1 ? "journey" : "journeys"}`;
  renderTable($("all-journeys"), intents);
}

function renderReviewList(container, intents, recovery) {
  container.replaceChildren();
  if (state.intentsError) {
    container.append(emptyState("Review queue unavailable", state.intentsError));
    return;
  }
  if (!intents.length) {
    container.append(emptyState(recovery ? "No uncertain writes" : "Nothing awaiting review", recovery ? "If a connector response is lost, the operation will appear here for verification." : "Eligible return requests appear here when the policy requires approval.", { symbol: recovery ? "◎" : "✓" }));
    return;
  }
  for (const intent of intents) {
    const card = element("article", "review-card");
    const top = element("div", "review-card-top");
    top.append(element("h3", "", CAPABILITY_LABELS[intent.capability] || intent.capability), statusBadge(intent.status));
    const identity = element("p", "", `Order ${intent.input?.order_id || "—"} · ${shortID(intent.id)}`);
    const note = element("p", "", recovery ? "The write may already exist. Verify the source before considering another operation." : `Policy v${intent.policy_version ?? "—"} · Requested ${readableDate(intent.created_at)}`);
    const button = element("button", "button secondary", recovery ? "Inspect and verify →" : "Review execution plan →");
    button.type = "button";
    button.addEventListener("click", () => showJourney(intent));
    card.append(top, identity, note, button);
    container.append(card);
  }
}

function go(page) { window.location.hash = page; }
function renderPage() {
  let page = window.location.hash.slice(1) || "overview";
  if (!Object.prototype.hasOwnProperty.call(PAGE_LABELS, page)) page = "overview";
  document.querySelectorAll(".page").forEach((node) => { node.hidden = node.id !== `page-${page}`; });
  document.querySelectorAll("[data-page]").forEach((node) => {
    const active = node.dataset.page === page;
    node.classList.toggle("active", active);
    if (active) node.setAttribute("aria-current", "page"); else node.removeAttribute("aria-current");
  });
  $("breadcrumb").textContent = PAGE_LABELS[page];
  document.title = `${PAGE_LABELS[page]} · Agent Gateway`;
}

function setPreset(name) {
  const preset = PRESETS[name];
  if (!preset) return;
  const agent = { orderId: "ord_1001", ...state.session?.agents[state.profile] };
  $("capability").value = preset.capability;
  $("request-input").value = json(typeof preset.input === "function" ? preset.input(agent) : preset.input);
  $("max-fee").value = "0";
  $("scenario-note-title").textContent = preset.title;
  $("scenario-note").textContent = preset.note;
  document.querySelectorAll("[data-preset]").forEach((node) => node.classList.toggle("active", node.dataset.preset === name));
  newKey();
  profileHint();
}

function profileHint() {
  const agent = state.session?.agents[state.profile];
  $("agent-profile-hint").textContent = agent ? agent.hint || IDENTITY_HINT : "Sign in with an agent credential to submit intents from the playground.";
  $("submit-intent").disabled = !agent || state.busy;
  if (agent) loadCapabilities();
}

async function loadCapabilities() {
  const profile = state.profile;
  if (!profile) return;
  try {
    if (!state.capabilities[profile]) state.capabilities[profile] = await api("/v1/capabilities", { role: "agent", profile });
    if (state.profile !== profile) return;
    const capability = state.capabilities[profile].capabilities.find((item) => item.id === $("capability").value);
    $("capability-description").textContent = capability?.description || "This capability is not available to the current principal.";
    $("capability-schema").textContent = json(capability?.input_schema || {});
  } catch (error) {
    $("capability-description").textContent = "Capability discovery unavailable. Refresh the workspace to retry.";
    $("capability-schema").textContent = error.message;
  }
}

async function submitIntent(replay = false) {
  if (state.busy) return;
  let request;
  if (replay) {
    if (!state.lastRequest) return;
    request = state.lastRequest;
  } else {
    let input;
    try { input = JSON.parse($("request-input").value); } catch { feedback("Request input must be valid JSON.", true); $("request-input").focus(); return; }
    if (!input || typeof input !== "object" || Array.isArray(input)) { feedback("Request input must be a JSON object.", true); return; }
    const maxFee = Number($("max-fee").value);
    if (!Number.isSafeInteger(maxFee) || maxFee < 0) { feedback("Maximum authorized fee must be a nonnegative whole number of cents.", true); return; }
    const key = $("idempotency-key").value.trim();
    if (!key) { feedback("Add an idempotency key before submitting.", true); return; }
    request = { body: { capability: $("capability").value, input, constraints: { max_fee_cents: maxFee } }, key, profile: state.profile };
  }
  state.busy = true;
  state.lastRequest = structuredClone(request);
  $("new-key").disabled = true;
  $("submit-intent").disabled = true;
  $("replay-intent").disabled = true;
  $("submit-intent").textContent = replay ? "Replaying…" : "Submitting…";
  try {
    const intent = await api("/v1/intents", { role: "agent", profile: request.profile, method: "POST", body: request.body, key: request.key });
    state.lastResult = intent;
    renderResponse(intent, replay);
    feedback(replay ? `Original intent retrieved: ${STATUS_LABELS[intent.status] || intent.status}.` : `Intent submitted: ${STATUS_LABELS[intent.status] || intent.status}.`);
    await loadData({ silent: true });
  } catch (error) {
    feedback(error.message, true);
    $("response-empty").hidden = true;
    $("response-content").hidden = false;
    $("response-status").replaceChildren(element("span", "status-badge", error.status ? "Request rejected" : "Response unavailable"));
    $("response-subtitle").textContent = error.status ? `HTTP ${error.status}` : "Connection error";
    $("response-json").textContent = json(error.data || { error: error.message });
    $("open-latest-journey").hidden = true;
    await loadData({ silent: true });
  } finally {
    state.busy = false;
    $("new-key").disabled = false;
    $("submit-intent").disabled = !state.session?.agents[state.profile];
    $("submit-intent").textContent = "Submit intent →";
    $("replay-intent").disabled = !state.lastRequest;
  }
}

function renderResponse(intent, replay = false) {
  $("response-empty").hidden = true;
  $("response-content").hidden = false;
  $("response-status").replaceChildren(statusBadge(intent.status));
  $("response-subtitle").textContent = `${replay ? "Replayed" : "Received"} · ${shortID(intent.id)}`;
  $("response-json").textContent = json({ id: intent.id, status: intent.status, result: intent.result, receipt: intent.receipt, error: intent.error });
  $("open-latest-journey").hidden = false;
}

function showJourney(intent, canManage = true) {
  state.selected = intent;
  state.selectedCanManage = canManage;
  renderDetail();
  if (!$("journey-dialog").open) $("journey-dialog").showModal();
  // Refresh from the authorized source without losing a valid initial rendering.
  if (canManage) api(`/v1/intents/${encodeURIComponent(intent.id)}`).then((fresh) => {
    if (state.selected === intent && !state.busy) { state.selected = fresh; renderDetail(); }
  }).catch((error) => {
    if (state.selected === intent && !state.busy) { $("detail-error").hidden = false; $("detail-error").textContent = error.message; }
  });
}

function renderDetail() {
  const intent = state.selected;
  if (!intent) return;
  renderReceipt(intent);
  $("dialog-title").textContent = CAPABILITY_LABELS[intent.capability] || intent.capability;
  $("detail-status").replaceChildren(statusBadge(intent.status));
  $("detail-created").textContent = readableDate(intent.created_at, true);
  $("detail-id").textContent = intent.id;
  const actionable = state.selectedCanManage && ["pending_approval", "verification_pending"].includes(intent.status);
  const pending = actionable && intent.status === "pending_approval" && can("reviewer");
  const reconcile = actionable && intent.status === "verification_pending" && can("reviewer");
  $("detail-action-area").hidden = !actionable;
  $("approve-intent").hidden = !pending;
  $("deny-intent").hidden = !pending;
  $("reconcile-intent").hidden = !reconcile;
  $("detail-action-copy").textContent = actionable && !can("reviewer")
    ? `${intent.status === "pending_approval" ? "Approving or denying this plan" : "Verifying the source result"} requires the reviewer permission. Your session has ${permissionSummary(state.session.operator.permissions)}.`
    : pending
    ? `Approval authorizes this execution plan under policy v${intent.policy_version ?? "—"}. Review the request, constraints, and plan below before approving.${intent.approval?.expires_at ? ` Expires ${readableDate(intent.approval.expires_at, true)}.` : ""}`
    : "The connector response was uncertain. Query the source for this operation's result. This action does not blindly repeat the write.";
  $("detail-error").hidden = !intent.error;
  $("detail-error").textContent = intent.error ? `${intent.error.code || "Error"}: ${intent.error.message || json(intent.error)}` : "";
  $("detail-result").textContent = json({ result: intent.result, receipt: intent.receipt });
  $("detail-plan").textContent = json({ capability: intent.capability, input: intent.input, constraints: intent.constraints, policy_version: intent.policy_version, plan: intent.plan, approval: intent.approval });
  const events = $("detail-events");
  events.replaceChildren();
  for (const event of intent.events || []) {
    const item = element("li");
    const dot = element("span", "event-dot");
    dot.setAttribute("aria-hidden", "true");
    const body = element("div", "event-body");
    const heading = element("div", "event-title-row");
    heading.append(element("span", "event-title", String(event.type || "Event").replace(/[._]/g, " ")), element("time", "event-time", readableDate(event.created_at, true)));
    body.append(heading);
    if (event.data && Object.keys(event.data).length) body.append(element("pre", "event-data", json(event.data)));
    item.append(dot, body);
    events.append(item);
  }
  if (!intent.events?.length) events.append(element("li", "event-data", "No events returned for this intent."));
}

function receiptID(value) {
  return element("span", "receipt-identifier", value || "—");
}

function receiptTime(value) {
  const time = element("time", "receipt-time", readableDate(value));
  if (value) time.dateTime = value;
  return time;
}

function receiptDecision(value) {
  return { allowed: "Allowed", denied: "Denied", not_evaluated: "Not evaluated" }[value] || "Not evaluated";
}

function receiptOperator(operator) {
  if (operator.status === "pending") return ["Waiting for an operator"];
  if (operator.status === "not_required") return ["Not required"];
  const labels = { approved: "Approved", denied: "Declined", expired: "Approval expired", stale: "Approval is out of date", invalidated: "Approval is no longer valid" };
  const parts = [labels[operator.status] || "Not required"];
  if (operator.operator_id) parts.push(" by ", receiptID(operator.operator_id));
  if (operator.at) parts.push(" · ", receiptTime(operator.at));
  return parts;
}

function receiptConfirmation(confirmation) {
  if (confirmation.status === "not_confirmed") return ["Not confirmed by the company's system"];
  const labels = { verified: "Confirmed by ", authoritative_read: "Retrieved from ", cached_read: "Cached information from " };
  const parts = [labels[confirmation.status] || "Information from ", confirmation.provider || "the company's system"];
  if (confirmation.return_id) parts.push(" · return ", receiptID(confirmation.return_id));
  if (confirmation.verified_at) parts.push(" · ", receiptTime(confirmation.verified_at));
  if (confirmation.as_of) parts.push(" · As of ", receiptTime(confirmation.as_of));
  return parts;
}

function receiptRows(receipt) {
  const auth = receipt.authorization;
  const requested = receipt.requested_by;
  const activities = { "returns.create": "starting a return", "orders.track": "tracking an order", "products.search": "searching products" };
  const activity = activities[auth.scope] || "this operation";
  let authorization = [receiptDecision(auth.decision), " — ", auth.reason];
  if (auth.decision === "allowed") {
    authorization = ["Allowed — customer grant ", receiptID(auth.grant_id), ` covers ${activity}`];
  } else if (auth.decision === "denied" && auth.grant_id) {
    authorization.push(/[.!?]$/.test(auth.reason.trimEnd()) ? " Grant: " : ". Grant: ", receiptID(auth.grant_id));
  }
  authorization.push(element("span", "receipt-scope", ` Scope: ${auth.scope}`));
  const policy = [`${receiptDecision(auth.policy_decision)} — policy version ${auth.policy_version}. ${auth.policy_reason}`];
  if (auth.terms) policy.push(` Fee: ${(auth.terms.fee_cents / 100).toFixed(2)} ${auth.terms.currency}.`);
  const requester = [receiptID(requested.principal_id)];
  if (requested.customer_id) requester.push(", acting for customer ", receiptID(requested.customer_id));
  requester.push(" · ", receiptTime(requested.at));
  return [
    ["Requested by", requester],
    ["Authorization", authorization],
    ["Policy", policy],
    ["Operator decision", receiptOperator(receipt.operator_decision)],
    ["Company confirmation", receiptConfirmation(receipt.company_confirmation)],
    ["Still unresolved", [receipt.unresolved.join(" ") || "Nothing is open."]],
  ];
}

async function renderReceipt(intent) {
  let section = $("operation-receipt");
  if (!section) {
    section = $("receipt-section-template").content.firstElementChild.cloneNode(true);
    $("detail-events").closest("section").before(section);
  }
  section.replaceChildren(element("h3", "", "Receipt"), element("p", "", "Loading receipt…"));
  try {
    const receipt = await api(`/v1/intents/${encodeURIComponent(intent.id)}/receipt`);
    if (state.selected !== intent) return;
    const card = element("article", "receipt-card");
    const statuses = { completed: "succeeded", denied: "denied", unresolved: "verification_pending", awaiting_approval: "pending_approval", needs_input: "needs_input", failed: "failed" };
    const outcomes = { completed: "Completed", denied: "Denied", unresolved: "Unresolved", awaiting_approval: "Awaiting approval", needs_input: "Needs information", failed: "Failed" };
    card.append(element("p", "receipt-business", receipt.business.display_name), element("span", `status-badge receipt-outcome status-${statuses[receipt.outcome]}`, outcomes[receipt.outcome]), element("h4", "receipt-headline", receipt.headline));
    if (receipt.simulated) card.append(element("p", "receipt-simulated", receipt.simulated_notice));
    const rows = receiptRows(receipt);
    const list = element("dl", "receipt-rows");
    const plainRows = [];
    rows.forEach(([label, parts]) => {
      const value = element("dd");
      value.append(...parts);
      list.append(element("dt", "", label), value);
      plainRows.push(`${label}: ${value.textContent}`);
    });
    const reference = element("p", "receipt-reference", `${receipt.title} · `);
    reference.append(receiptID(receipt.intent_id));
    card.append(list, reference);
    const actions = element("div", "detail-buttons");
    for (const [label, value] of [["Copy receipt", [receipt.business.display_name, receipt.title, receipt.headline, receipt.simulated_notice, ...plainRows, receipt.intent_id].filter(Boolean).join("\n")], ["Copy JSON", json(receipt)]]) {
      const button = element("button", "inline-button", label);
      button.type = "button";
      button.addEventListener("click", async () => {
        try { await navigator.clipboard.writeText(value); button.textContent = "Copied"; }
        catch { button.textContent = "Copy unavailable"; }
      });
      actions.append(button);
    }
    section.replaceChildren(element("h3", "", "Receipt"), card, actions);
  } catch (error) {
    if (state.selected === intent) section.replaceChildren(element("h3", "", "Receipt"), element("p", "detail-error", `Receipt unavailable: ${error.message}`));
  }
}

async function performDecision(decision) {
  if (!state.selected || state.busy || !state.selectedCanManage || !can("reviewer")) return;
  state.busy = true;
  const target = state.selected;
  const buttons = [$("approve-intent"), $("deny-intent"), $("reconcile-intent")];
  buttons.forEach((button) => { button.disabled = true; });
  try {
    const reconcile = decision === "reconcile";
    const body = reconcile ? {} : { decision, plan_hash: target.approval?.plan_hash };
    const fresh = await api(`/v1/intents/${encodeURIComponent(target.id)}/${reconcile ? "reconcile" : "approval"}`, { method: "POST", body });
    state.selected = fresh;
    renderDetail();
    if (state.lastResult?.id === fresh.id) { state.lastResult = fresh; renderResponse(fresh); }
    $("screen-reader-message").textContent = `Intent is now ${STATUS_LABELS[fresh.status] || fresh.status}.`;
    await loadData({ silent: true });
  } catch (error) {
    if (error.uncertain || error.status === 409) {
      try {
        const fresh = await api(`/v1/intents/${encodeURIComponent(target.id)}`);
        if (state.selected === target) { state.selected = fresh; renderDetail(); }
      } catch { /* Keep the last known journey; the message below says it may be out of date. */ }
    }
    $("detail-error").hidden = false;
    $("detail-error").textContent = error.message;
    $("screen-reader-message").textContent = error.message;
    await loadData({ silent: true });
  } finally {
    state.busy = false;
    buttons.forEach((button) => { button.disabled = false; });
  }
}

function fillPolicyForm() {
  if (!state.policy) return;
  $("return-window").value = state.policy.return_window_days;
  $("return-fee").value = state.policy.return_fee_cents;
  $("require-approval").checked = Boolean(state.policy.require_return_approval);
  $("policy-form").dataset.loaded = "true";
  $("policy-form").dataset.version = String(state.policy.version);
  markSimulationStale();
}

function markSimulationStale() {
  if ($("simulation-panel") && !$("simulation-panel").hidden) {
    $("simulation-stale").hidden = false;
  }
}

async function previewPolicy() {
  if (!$("policy-form").reportValidity()) return;
  const button = $("preview-policy");
  button.disabled = true;
  button.textContent = "Replaying…";
  const draft = { return_window_days: Number($("return-window").value), return_fee_cents: Number($("return-fee").value), require_return_approval: $("require-approval").checked };
  try {
    const result = await api("/v1/policies/simulate", { method: "POST", body: draft });
    $("simulation-panel").hidden = false;
    $("simulation-notice").textContent = result.notice;
    $("simulation-context").textContent = `Last ${result.summary.replayed} return requests · Compared with policy v${result.current_policy_version} · Draft: ${draft.return_window_days} days / $${(draft.return_fee_cents / 100).toFixed(2)}`;
    $("simulation-stale").hidden = Number($("return-window").value) === draft.return_window_days && Number($("return-fee").value) === draft.return_fee_cents && $("require-approval").checked === draft.require_return_approval;
    $("simulation-summary").replaceChildren(...[["approved_to_denied", "would flip to denied"], ["denied_to_approved", "would flip to approved"], ["unchanged", "unchanged"], ["not_replayable", "missing evidence"]].map(([key, label]) => element("span", `simulation-chip ${key}`, `${result.summary[key]} ${label}`)));
    const rows = result.rows.map(row => {
      const tr = element("tr", row.change.includes("_to_") ? "simulation-flip" : "");
      const request = element("td");
      request.append(element("strong", "", row.order_id || "Incomplete request"), element("small", "", readableDate(row.created_at)), element("small", "simulation-id", row.intent_id));
      tr.append(request);
      for (const [key, value] of [["actual", row.actual], ["simulated", row.simulated]]) {
        const cell = element("td");
        cell.append(element("span", `simulation-outcome outcome-${value.outcome}`, value.outcome), element("p", "", value.reason));
        if (key === "actual") cell.append(element("small", "", `Policy v${value.policy_version ?? "unknown"}`));
        tr.append(cell);
      }
      return tr;
    });
    $("simulation-rows").replaceChildren(...rows);
    $("simulation-empty").hidden = rows.length !== 0;
  } catch (error) {
    feedback(error.message, true);
  } finally {
    button.disabled = false;
    button.textContent = "Preview against past requests";
  }
}

function renderPolicyAccess() {
  const editable = can("policy_editor");
  for (const id of ["return-window", "return-fee", "require-approval"]) $(id).disabled = !editable;
  $("save-policy").disabled = !editable || !state.policy || state.busy;
  $("policy-access").hidden = editable;
  $("policy-access").textContent = editable ? "" : `Changing policy requires the policy editor permission. Your session has ${permissionSummary(state.session?.operator.permissions)}.`;
}

async function savePolicy(event) {
  event.preventDefault();
  if (state.busy || !state.policy || !can("policy_editor")) return;
  const windowDays = Number($("return-window").value);
  const fee = Number($("return-fee").value);
  if (!Number.isSafeInteger(windowDays) || windowDays < 1 || windowDays > 365 || !Number.isSafeInteger(fee) || fee < 0 || fee > 100000) { feedback("Use a return window from 1 to 365 days and a fee from 0 to 100,000 cents.", true); return; }
  state.busy = true;
  $("save-policy").disabled = true;
  $("save-policy").textContent = "Saving…";
  try {
    const policy = await api("/v1/policies", { method: "PATCH", body: { version: Number($("policy-form").dataset.version), return_window_days: windowDays, return_fee_cents: fee, require_return_approval: $("require-approval").checked } });
    state.policy = policy;
    fillPolicyForm();
    renderWorkspace();
    feedback(`Policy v${policy.version} saved. Pending approval plans must match the current policy.`);
    await loadData({ silent: true });
  } catch (error) {
    feedback(error.message, true);
    if (error.status === 409) await loadData({ silent: true, fillPolicy: true });
  } finally {
    state.busy = false;
    renderPolicyAccess();
    $("save-policy").textContent = "Save policy";
  }
}

function setup() {
  newKey();
  renderPage();
  window.addEventListener("hashchange", renderPage);
  document.querySelectorAll("[data-go]").forEach((button) => button.addEventListener("click", () => go(button.dataset.go)));
  document.querySelectorAll("[data-preset]").forEach((button) => button.addEventListener("click", () => setPreset(button.dataset.preset)));
  $("refresh-button").addEventListener("click", () => { state.capabilities = {}; loadCapabilities(); loadData({ fillPolicy: true }); });
  $("dismiss-feedback").addEventListener("click", () => { $("feedback").hidden = true; });
  $("new-key").addEventListener("click", newKey);
  $("intent-form").addEventListener("submit", (event) => { event.preventDefault(); submitIntent(); });
  $("replay-intent").addEventListener("click", () => submitIntent(true));
  $("capability").addEventListener("change", () => {
    const mapping = { "products.search": "search", "orders.track": "track", "returns.create": "return" };
    setPreset(mapping[$("capability").value]);
  });
  $("agent-profile").addEventListener("change", () => { state.profile = $("agent-profile").value; newKey(); profileHint(); });
  $("journey-search").addEventListener("input", renderJourneySearch);
  $("status-filter").addEventListener("change", renderJourneySearch);
  $("open-latest-journey").addEventListener("click", openLatestJourney);
  $("close-dialog").addEventListener("click", () => $("journey-dialog").close());
  $("journey-dialog").addEventListener("click", (event) => { if (event.target === $("journey-dialog")) { const rect = $("journey-dialog").getBoundingClientRect(); if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) $("journey-dialog").close(); } });
  $("approve-intent").addEventListener("click", () => performDecision("approve"));
  $("deny-intent").addEventListener("click", () => performDecision("deny"));
  $("reconcile-intent").addEventListener("click", () => performDecision("reconcile"));
  $("policy-form").addEventListener("submit", savePolicy);
  $("preview-policy").addEventListener("click", previewPolicy);
  $("policy-form").addEventListener("input", markSimulationStale);
  $("copy-result").addEventListener("click", async () => {
    try { await navigator.clipboard.writeText($("detail-result").textContent); $("copy-result").textContent = "Copied"; setTimeout(() => { $("copy-result").textContent = "Copy JSON"; }, 1600); }
    catch { $("copy-result").textContent = "Select JSON to copy"; }
  });
  $("sign-in-form").addEventListener("submit", (event) => { event.preventDefault(); signInWith(manualCredentials()); });
  $("use-demo-credentials").addEventListener("click", () => signInWith(globalThis.AFI_LOCAL_DEMO));
  $("sign-out").addEventListener("click", () => signOut());
  $("demo-sign-in").hidden = !globalThis.AFI_LOCAL_DEMO;
  let saved = null;
  try { saved = JSON.parse(sessionStorage.getItem(SESSION_KEY)); } catch { /* Treat unreadable storage as signed out. */ }
  if (saved?.operator?.token) startSession(saved);
  else showSignIn();
}

/* The operator can open an agent's journey only if the gateway lets this operator read it. */
async function openLatestJourney() {
  const intent = state.lastResult;
  if (!intent) return;
  try {
    showJourney(await api(`/v1/intents/${encodeURIComponent(intent.id)}`), true);
  } catch (error) {
    if (!state.session) return;
    showJourney(intent, false);
    if (error.status !== 404) { $("detail-error").hidden = false; $("detail-error").textContent = error.message; }
  }
}

function manualCredentials() {
  const operator = $("operator-credential").value.trim();
  const agent = $("agent-credential").value.trim();
  return { operator: { token: operator, label: "Operator" }, agents: agent ? { agent: { token: agent, label: "Signed-in agent" } } : {} };
}

async function signInWith(credentials) {
  if (state.busy) return;
  const error = $("sign-in-error");
  if (!credentials?.operator?.token) {
    error.textContent = "Enter an operator credential.";
    error.hidden = false;
    $("operator-credential").focus();
    return;
  }
  const session = { operator: { ...credentials.operator }, agents: structuredClone(credentials.agents || {}), demo: credentials === globalThis.AFI_LOCAL_DEMO };
  state.busy = true;
  $("sign-in-submit").disabled = true;
  $("use-demo-credentials").disabled = true;
  error.hidden = true;
  let verified = false;
  try {
    const view = await verify(session.operator.token, "/v1/session", "operator");
    session.operator.permissions = Array.isArray(view?.permissions) ? view.permissions : [];
    for (const agent of Object.values(session.agents)) {
      await verify(agent.token, "/v1/capabilities", "agent");
      await refuseOperatorAsAgent(agent.token);
    }
    verified = true;
  } catch (failure) {
    error.textContent = failure.message;
    error.hidden = false;
  } finally {
    state.busy = false;
    $("sign-in-submit").disabled = false;
    $("use-demo-credentials").disabled = false;
  }
  if (verified) startSession(session);
}

async function verify(token, path, role) {
  let response;
  try {
    response = await fetch(path, { headers: { Authorization: `Bearer ${token}`, Accept: "application/json" }, credentials: "omit" });
  } catch {
    throw new Error("The gateway could not be reached. Check that the server is running, then try again.");
  }
  let data = null;
  if (response.ok) {
    try { data = await response.json(); } catch { /* Verified; the body is optional for this check. */ }
    return data;
  }
  try { data = await response.json(); } catch { /* The status still gives useful context. */ }
  const label = role === "operator" ? "Operator" : "Agent";
  if (response.status === 401) throw new Error(`${label} credential was not recognized.`);
  if (response.status === 403) throw new Error(`${label} credential was refused: ${apiError(data, response)}.`);
  throw new Error(apiError(data, response));
}

/* Any operator credential, whatever its permissions, may read its own operator session. */
async function refuseOperatorAsAgent(token) {
  let response;
  try {
    response = await fetch("/v1/session", { headers: { Authorization: `Bearer ${token}`, Accept: "application/json" }, credentials: "omit" });
  } catch {
    throw new Error("The gateway could not be reached. Check that the server is running, then try again.");
  }
  if (response.ok) throw new Error("The agent credential is an operator credential. The playground submits intents as an agent.");
}

function startSession(session) {
  state.session = session;
  try { sessionStorage.setItem(SESSION_KEY, JSON.stringify(session)); } catch { /* The session still works until reload. */ }
  $("sign-in-form").reset();
  $("sign-in-error").hidden = true;
  document.body.classList.remove("signed-out");
  $("operator-name").textContent = session.operator.label;
  $("operator-avatar").textContent = session.operator.label.split(/\s+/).map((word) => word[0]).join("").slice(0, 2).toUpperCase();
  renderOperatorMode();
  $("agent-profile").replaceChildren(...Object.entries(session.agents).map(([id, agent]) => {
    const option = element("option", "", agent.label);
    option.value = id;
    return option;
  }));
  $("agent-profile").disabled = !Object.keys(session.agents).length;
  state.profile = Object.keys(session.agents)[0] || null;
  setPreset("search");
  profileHint();
  renderPage();
  loadData({ fillPolicy: true });
}

function renderOperatorMode() {
  const roles = permissionSummary(state.session.operator.permissions);
  $("operator-mode").textContent = state.session.demo ? `Local demo · ${roles}` : roles;
}

/* The gateway is the authority on permissions; refresh them on every load. */
function applyOperatorSession(view) {
  if (!Array.isArray(view?.permissions)) return;
  state.session.operator.permissions = view.permissions;
  window.dispatchEvent(new Event("afi-session-change"));
  try { sessionStorage.setItem(SESSION_KEY, JSON.stringify(state.session)); } catch { /* Kept in memory. */ }
  renderOperatorMode();
  renderPolicyAccess();
  if (state.selected && !state.busy) renderDetail();
}

/* Reload so nothing rendered for the previous session (responses, journeys, policies) survives. */
function signOut(message) {
  state.session = null;
  try {
    sessionStorage.removeItem(SESSION_KEY);
    if (message) sessionStorage.setItem(SIGN_OUT_MESSAGE_KEY, message);
  } catch { /* Nothing stored. */ }
  window.location.reload();
}

function showSignIn() {
  let message = null;
  try {
    message = sessionStorage.getItem(SIGN_OUT_MESSAGE_KEY);
    sessionStorage.removeItem(SIGN_OUT_MESSAGE_KEY);
  } catch { /* No message to show. */ }
  document.body.classList.add("signed-out");
  $("sign-in-error").textContent = message || "";
  $("sign-in-error").hidden = !message;
  $("operator-credential").focus();
}

setup();
