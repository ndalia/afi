"use strict";

const delegation = { session: null, clients: [], pending: null, busy: false };
const byID = (id) => document.getElementById(id);
const scopeLabels = {
  "products.search": "Search products",
  "orders.track": "Read order status",
  "returns.create": "Request eligible returns",
};

function node(tag, text, className) {
  const item = document.createElement(tag);
  if (text !== undefined) item.textContent = text;
  if (className) item.className = className;
  return item;
}

function message(text, error = false) {
  byID("delegation-status").textContent = text;
  byID("delegation-status").classList.toggle("error", error);
}

async function customerAPI(path, { method = "GET", body, key } = {}) {
  const headers = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET") headers["X-CSRF-Token"] = delegation.session?.csrf_token || "";
  if (key) headers["Idempotency-Key"] = key;
  let response;
  try {
    response = await fetch(path, { method, headers, credentials: "same-origin", body: body === undefined ? undefined : JSON.stringify(body) });
  } catch {
    const error = new Error(method === "POST" ? "The response was lost. Keep the form unchanged and submit again to check the same request." : "The gateway could not be reached. Refresh to retry.");
    error.uncertain = method === "POST";
    throw error;
  }
  let data;
  try { data = await response.json(); } catch { /* Handle absent bodies by status. */ }
  if (!response.ok) {
    const detail = data?.detail;
    const error = new Error(typeof detail === "string" ? detail : detail?.message || `Request failed (${response.status}).`);
    error.status = response.status;
    if (response.status === 401) {
      delegation.session = null;
      clearToken();
      byID("customer-workspace").hidden = true;
      byID("customer-sign-in").hidden = false;
    }
    throw error;
  }
  return data;
}

function clearToken() {
  byID("delegation-token").textContent = "";
  byID("delegation-token-panel").hidden = true;
}

function renderScopes() {
  const client = delegation.clients.find((item) => item.client_id === byID("delegation-client").value);
  const container = byID("delegation-scopes");
  container.replaceChildren();
  for (const scope of client?.scopes || []) {
    const label = node("label", undefined, "checkbox-field");
    const checkbox = node("input");
    checkbox.type = "checkbox";
    checkbox.value = scope;
    checkbox.name = "scope";
    checkbox.checked = scope === "products.search" || scope === "orders.track";
    label.append(checkbox, node("span", scopeLabels[scope] || scope));
    container.append(label);
  }
  byID("delegation-submit").disabled = delegation.busy || !client;
}

async function refreshGrants() {
  const container = byID("delegation-grants");
  byID("refresh-delegations").disabled = true;
  try {
    const response = await customerAPI("/v1/delegations");
    if (!Array.isArray(response?.grants)) throw new Error("The grant list was invalid. Refresh to retry.");
    container.replaceChildren();
    if (!response.grants.length) container.append(node("p", "You have not granted any agent access."));
    for (const grant of response.grants) {
      const card = node("article", undefined, "grant-card");
      const client = delegation.clients.find((item) => item.client_id === grant.client_id);
      card.append(node("h3", client?.display_name || grant.client_id), node("p", `Permissions: ${(grant.scopes || []).map((scope) => scopeLabels[scope] || scope).join(", ")}`));
      card.append(node("p", `Resources: ${grant.allowed_resources?.join(", ") || "Authorized customer account"}`));
      const expired = new Date(grant.expires_at).getTime() <= Date.now();
      card.append(node("p", `${grant.revoked_at ? "Revoked" : expired ? "Expired" : "Active"} · Expires ${new Date(grant.expires_at).toLocaleString()}`));
      if (!grant.revoked_at && !expired) {
        const button = node("button", "Revoke access", "button danger");
        button.type = "button";
        button.addEventListener("click", async () => {
          button.disabled = true;
          try {
            await customerAPI(`/v1/delegations/${encodeURIComponent(grant.id)}`, { method: "DELETE" });
            clearToken();
            message("Agent access revoked.");
            await refreshGrants();
          } catch (error) { message(error.message, true); button.disabled = false; }
        });
        card.append(button);
      }
      container.append(card);
    }
  } catch (error) {
    container.replaceChildren(node("p", "Grants unavailable. Refresh to retry."));
    message(error.message, true);
  } finally { byID("refresh-delegations").disabled = false; }
}

async function createGrant(event) {
  event.preventDefault();
  if (delegation.busy || !delegation.session) return;
  const scopes = [...document.querySelectorAll('#delegation-scopes input:checked')].map((input) => input.value);
  if (!scopes.length) { message("Select at least one permission.", true); return; }
  if (!byID("delegation-confirm").checked) { message("Confirm the selected access before continuing.", true); return; }
  const resources = byID("delegation-resources").value.split(/[\n,]/).map((id) => id.trim()).filter(Boolean)
    .map((id) => id.startsWith("order:") ? id : `order:${id}`);
  const body = { client_id: byID("delegation-client").value, scopes, allowed_resources: resources.length ? [...new Set(resources)] : null, expires_in_seconds: Number(byID("delegation-duration").value), consent_version: "afi-v1", confirmed: true };
  const fingerprint = JSON.stringify(body);
  if (delegation.pending && delegation.pending.fingerprint !== fingerprint) {
    message("A previous grant request is unresolved. Restore its selected fields and submit again before creating a different grant.", true);
    return;
  }
  if (!delegation.pending) delegation.pending = { fingerprint, key: crypto.randomUUID() };
  delegation.busy = true;
  byID("delegation-submit").disabled = true;
  clearToken();
  try {
    const result = await customerAPI("/v1/delegations", { method: "POST", body, key: delegation.pending.key });
    if (!result?.grant) {
      const error = new Error("The grant response was incomplete. Submit the unchanged form again to check the same request.");
      error.uncertain = true;
      throw error;
    }
    delegation.pending = null;
    byID("delegation-retry-hint").hidden = true;
    if (typeof result.agent_token === "string" && result.agent_token) {
      byID("delegation-token").textContent = result.agent_token;
      byID("delegation-token-panel").hidden = false;
      message("Access granted. The credential is shown once below; store it securely in your agent's credential configuration.");
    } else message("The grant already exists. Its credential is not returned on replay. Revoke and create a new grant if the credential was not received.");
    byID("delegation-confirm").checked = false;
    await refreshGrants();
  } catch (error) {
    if (!error.uncertain && error.status && error.status < 500) delegation.pending = null;
    byID("delegation-retry-hint").hidden = !delegation.pending;
    message(error.message, true);
  } finally {
    delegation.busy = false;
    renderSubmitAccess();
  }
}

function renderSubmitAccess() {
  byID("delegation-submit").disabled = !delegation.session || !delegation.clients.length;
}

async function initializeDelegation() {
  byID("delegation-client").addEventListener("change", renderScopes);
  byID("delegation-form").addEventListener("submit", createGrant);
  byID("clear-delegation-token").addEventListener("click", clearToken);
  byID("refresh-delegations").addEventListener("click", refreshGrants);
  byID("customer-logout").addEventListener("click", async () => {
    byID("customer-logout").disabled = true;
    try { await customerAPI("/auth/customer-logout", { method: "POST", body: {} }); clearToken(); window.location.reload(); }
    catch (error) { message(error.message, true); byID("customer-logout").disabled = false; }
  });
  window.addEventListener("pagehide", clearToken);
  try {
    const config = await customerAPI("/v1/auth/config");
    if (config.customer_login_url?.startsWith("/auth/login?")) byID("customer-login").href = config.customer_login_url;
    if (config.mode !== "oidc") {
      byID("customer-login").hidden = true;
      message("Customer identity-provider sign-in is not configured in this local demo.");
      return;
    }
    delegation.session = await customerAPI("/v1/customer-session");
    byID("customer-identity").textContent = `Signed in as customer ${delegation.session.customer_id}`;
    const catalog = await customerAPI("/v1/delegation-clients");
    if (!Array.isArray(catalog?.clients)) throw new Error("Registered agents could not be loaded.");
    delegation.clients = catalog.clients;
    byID("delegation-client").replaceChildren(...catalog.clients.map((client) => {
      const option = node("option", client.display_name);
      option.value = client.client_id;
      return option;
    }));
    renderScopes();
    byID("customer-workspace").hidden = false;
    byID("customer-sign-in").hidden = true;
    message(catalog.clients.length ? "Select the access you want to grant." : "No registered agent applications are available. Ask your company administrator to register one.");
    await refreshGrants();
  } catch (error) {
    if (error.status === 401) message("Sign in with your customer identity to manage agent access.");
    else message(error.message, true);
  }
}

initializeDelegation();
