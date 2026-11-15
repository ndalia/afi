"use strict";

const lab = { session: null, available: false, run: null, running: false, selected: null,
  rows: new Map(), timer: null, fetching: false, submitting: false, stopped: false };
const publicLab = { available: false, run: null, running: false, fetching: false, submitting: false, timer: null };
const el = (id) => document.getElementById(id);
const states = new Set(["running", "passed", "failed", "skipped", "completed", "pending", "idle"]);
const labels = { running: "Running", passed: "Passed", failed: "Failed", skipped: "Skipped", completed: "Completed", pending: "Pending", idle: "No run yet" };

function message(text, error = false) {
  el("feedback").textContent = text;
  el("feedback").classList.toggle("error", error);
}

function status(node, value) {
  const safe = states.has(value) ? value : "pending";
  node.className = `status state-${safe}`;
  node.textContent = labels[safe];
}

function duration(value) {
  if (!Number.isFinite(value)) return "—";
  return value >= 1000 ? `${(value / 1000).toFixed(1)}s` : `${Math.round(value)}ms`;
}

function time(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Time unavailable" : date.toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}

function humanize(value) {
  return value.replace(/_/g, " ").replace(/\b\w/g, (character) => character.toUpperCase());
}

async function request(path, options = {}) {
  const response = await fetch(path, { credentials: "same-origin", ...options });
  let data;
  try { data = await response.json(); } catch { data = null; }
  if (!response.ok) {
    const detail = data?.detail;
    const error = new Error(typeof detail === "string" ? detail : detail?.message || `The lab returned HTTP ${response.status}.`);
    error.status = response.status;
    throw error;
  }
  return data;
}

function signedOut() {
  lab.session = null;
  lab.available = false;
  publicLab.available = false;
  el("sign-in").hidden = false;
  updateControl();
}

function updateControl() {
  el("run-all").disabled = !lab.session || !lab.available || lab.running || lab.submitting;
  updatePublicControl();
  el("run-button-label").textContent = lab.submitting ? "Starting run…" : lab.running ? "Scenarios running…" : lab.run ? "Run scenarios again" : "Run all scenarios";
}

function showEvidence() {
  const item = (lab.run?.cases || []).find((row) => row.id === lab.selected);
  el("evidence-empty").hidden = Boolean(item);
  el("evidence-content").hidden = !item;
  if (!item) return;
  status(el("evidence-status"), item.status);
  el("evidence-duration").textContent = duration(item.duration_ms);
  el("evidence-label").textContent = item.label || item.id;
  el("evidence-summary").textContent = item.summary || (item.status === "running" ? "The scenario is collecting evidence." : "No summary was returned.");
  el("evidence-json").textContent = JSON.stringify(item.evidence || {}, null, 2);
}

function renderCases(cases) {
  if (!cases.length) {
    if (lab.rows.size) { el("scenario-list").replaceChildren(); lab.rows.clear(); }
    el("scenario-count").textContent = lab.running ? "Preparing isolated fixtures…" : "No results yet";
    return;
  }
  if (!lab.rows.size) el("scenario-list").replaceChildren();
  const present = new Set(cases.map((item) => item.id));
  for (const [id, row] of lab.rows) {
    if (!present.has(id)) { row.wrapper.remove(); lab.rows.delete(id); }
  }
  for (const item of cases) {
    let row = lab.rows.get(item.id);
    if (!row) {
      const wrapper = document.createElement("div");
      wrapper.setAttribute("role", "listitem");
      const button = document.createElement("button");
      button.type = "button";
      button.className = "scenario-row";
      const name = document.createElement("span");
      name.className = "scenario-name";
      const title = document.createElement("span");
      const summary = document.createElement("small");
      name.append(title, summary);
      const badge = document.createElement("span");
      const elapsed = document.createElement("span");
      elapsed.className = "scenario-time";
      button.append(name, badge, elapsed);
      wrapper.append(button);
      button.addEventListener("click", () => {
        lab.selected = item.id;
        for (const [id, other] of lab.rows) other.button.setAttribute("aria-pressed", String(id === lab.selected));
        showEvidence();
      });
      row = { wrapper, button, title, summary, badge, elapsed };
      lab.rows.set(item.id, row);
      el("scenario-list").append(wrapper);
    }
    row.title.textContent = item.label || item.id;
    row.summary.textContent = item.summary || "Collecting evidence…";
    status(row.badge, item.status);
    row.elapsed.textContent = duration(item.duration_ms);
    row.button.setAttribute("aria-pressed", String(item.id === lab.selected));
  }
  el("scenario-count").textContent = `${cases.length} scenario${cases.length === 1 ? "" : "s"}`;
}

function renderMetrics(metrics) {
  const values = [];
  for (const [key, value] of Object.entries(metrics || {})) {
    if (["number", "string", "boolean"].includes(typeof value)) values.push([humanize(key), value]);
    else if (value && typeof value === "object" && !Array.isArray(value)) {
      for (const [child, scalar] of Object.entries(value)) {
        if (["number", "string", "boolean"].includes(typeof scalar)) values.push([humanize(`${key}_${child}`), scalar]);
      }
    }
  }
  el("metrics-section").hidden = !values.length;
  el("metrics").replaceChildren();
  for (const [label, value] of values) {
    const group = document.createElement("div"); group.className = "metric";
    const term = document.createElement("dt"); term.textContent = label;
    const definition = document.createElement("dd"); definition.textContent = typeof value === "number" ? value.toLocaleString() : String(value);
    group.append(term, definition); el("metrics").append(group);
  }
}

function render() {
  const run = lab.run;
  const cases = Array.isArray(run?.cases) ? run.cases : [];
  if (lab.selected && !cases.some((item) => item.id === lab.selected)) lab.selected = null;
  if (!lab.selected && cases.length) lab.selected = cases.find((item) => item.status === "running")?.id || cases[0].id;
  status(el("run-state"), run?.status || (lab.running ? "running" : "idle"));
  el("run-time").textContent = run ? `${lab.running ? "Started" : "Finished"} ${time(run.finished_at || run.started_at)}` : "Ready when you are";
  const passed = cases.filter((item) => item.status === "passed").length;
  const failed = cases.filter((item) => item.status === "failed").length;
  const done = cases.filter((item) => ["passed", "failed", "skipped"].includes(item.status)).length;
  const total = Number.isInteger(run?.summary?.total) ? Math.max(run.summary.total, cases.length) : cases.length;
  el("passed-count").textContent = run ? String(passed) : "—";
  el("failed-count").textContent = run ? String(failed) : "—";
  el("failed-count").classList.toggle("has-failures", failed > 0);
  el("remaining-count").textContent = run ? String(Math.max(0, total - done)) : "—";
  el("progress-fill").style.width = `${total ? (done / total) * 100 : 0}%`;
  renderCases(cases); showEvidence(); renderMetrics(run?.metrics);
  el("view-business").href = run && !lab.running ? `/mock-business?run_id=${encodeURIComponent(run.id)}` : "/mock-business";
  updateControl();
}

function schedule() {
  clearTimeout(lab.timer);
  if (lab.running && !document.hidden && !lab.stopped) lab.timer = setTimeout(refresh, 800);
}

async function refresh() {
  if (lab.fetching || lab.stopped) return;
  lab.fetching = true;
  el("refresh-state").disabled = true;
  try {
    if (!lab.session) {
      lab.session = await request("/v1/session");
      el("sign-in").hidden = true;
    }
    const result = await request("/lab/api/state");
    if (!result || typeof result.available !== "boolean") throw new Error("The lab returned an invalid state. Refresh to try again.");
    lab.available = result.available;
    lab.run = result.run || null;
    lab.running = Boolean(result.running || lab.run?.status === "running");
    render();
    if (!result.available) message("The scenario runner is unavailable. Check the local lab setup and refresh.", true);
    else if (lab.run?.error) message(lab.run.error, true);
    else if (lab.running) message("Scenarios are running. Evidence updates automatically; your existing merchant data is preserved.");
    else if (lab.run?.status === "failed" || (lab.run?.cases || []).some((item) => item.status === "failed")) message("The run contains failures. Select a scenario to inspect the evidence.", true);
    else if (lab.run) message("Run complete. Select a scenario to inspect its evidence, or run again with fresh data.");
    else message("Sign-in verified. Run all scenarios to test caching, approvals and failure recovery.");
  } catch (error) {
    if (error.status === 401) {
      signedOut();
      message("Sign in with your local operator account to run the scenarios.");
    } else {
      message(`${error.message || "The local lab could not be reached."} Use Refresh to reconnect.`, true);
    }
  } finally {
    lab.fetching = false;
    el("refresh-state").disabled = false;
    updateControl(); schedule();
  }
}

async function startRun() {
  if (!lab.session || !lab.available || lab.running || lab.submitting) return;
  lab.submitting = true; updateControl();
  message("Starting a fresh isolated run…");
  let failure = null;
  try {
    const result = await request("/lab/api/runs", { method: "POST", headers: {
      "Content-Type": "application/json", "X-CSRF-Token": lab.session.csrf_token || "" }, body: "{}" });
    lab.run = result?.run || result;
    lab.running = true;
    lab.selected = null;
    render();
  } catch (error) {
    if (error.status === 401) signedOut();
    if (error.status !== 409) failure = error.message || "The response was lost. Refresh to check whether a run started.";
    message(error.status === 409 ? "A run is already active. Loading its progress…" : `${error.message || "The response was lost."} Refresh to check whether a run started.`, error.status !== 409);
  } finally {
    lab.submitting = false; updateControl();
    await refresh();
    if (failure && !lab.running) message(failure, true);
  }
}

el("run-all").addEventListener("click", startRun);
el("refresh-state").addEventListener("click", refreshAll);
document.addEventListener("visibilitychange", () => {
  clearTimeout(lab.timer);
  clearTimeout(publicLab.timer);
  if (!document.hidden) refreshAll();
});
window.addEventListener("pagehide", () => { lab.stopped = true; clearTimeout(lab.timer); clearTimeout(publicLab.timer); });
window.addEventListener("pageshow", () => { if (lab.stopped) { lab.stopped = false; refreshAll(); } });

function publicMessage(text, error = false) {
  el("public-feedback").textContent = text;
  el("public-feedback").classList.toggle("error", error);
}

function updatePublicControl() {
  el("test-public").disabled = !lab.session || !publicLab.available || publicLab.running || publicLab.submitting;
}

function publicFailed(run) {
  return run?.status === "failed" || Number(run?.summary?.failed) > 0 || (run?.cases || []).some((item) => item.status === "failed");
}

function publicSourceLink(value) {
  if (typeof value !== "string") return null;
  try {
    const url = new URL(value);
    return url.protocol === "https:" && url.hostname === "www.allbirds.com" && !url.port && !url.username && !url.password && !url.search && !url.hash && /^\/products\/[a-zA-Z0-9_-]+\/?$/.test(url.pathname) ? url.href : null;
  } catch { return null; }
}

function publicPrice(product) {
  if (!Number.isFinite(product.price_cents) || product.price_cents < 0 || typeof product.currency !== "string") return "Price not published";
  try { return new Intl.NumberFormat(undefined, { style: "currency", currency: product.currency }).format(product.price_cents / 100); }
  catch { return "Price not published"; }
}

function textNode(tag, text, className) {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

function renderPublic() {
  const run = publicLab.run;
  el("public-run-info").hidden = !run;
  status(el("public-status"), publicFailed(run) ? "failed" : run?.status || "idle");
  el("public-time").textContent = run ? `${publicLab.running ? "Started" : "Tested"} ${time(run.finished_at || run.started_at)}` : "";
  el("public-products").replaceChildren();
  const products = !publicLab.running && !publicFailed(run) && run?.source?.real_public_data === true && Array.isArray(run?.business?.products) ? run.business.products.slice(0, 5) : [];
  el("public-products").hidden = !products.length;
  for (const product of products) {
    const article = document.createElement("article"); article.className = "public-product";
    const description = document.createElement("div");
    description.append(textNode("h3", product.name || "Unnamed public product"));
    if (product.description) description.append(textNode("p", String(product.description).slice(0, 220)));
    const href = publicSourceLink(run.source.source_links?.[product.id]);
    if (href) {
      const link = textNode("a", "View source on Allbirds ↗");
      link.href = href; link.target = "_blank"; link.rel = "noopener noreferrer";
      description.append(link);
    }
    const price = document.createElement("div");
    price.append(textNode("p", publicPrice(product), "public-price"), textNode("p", "Stock quantity not published", "public-inventory"));
    article.append(description, price); el("public-products").append(article);
  }
  el("public-metrics").replaceChildren();
  const metrics = Object.entries(run?.metrics || {}).filter(([key, value]) => ["network_reads", "cache_hits", "cache_misses", "provider_writes"].includes(key) && Number.isFinite(value));
  el("public-metrics").hidden = !metrics.length;
  for (const [key, value] of metrics) {
    const group = document.createElement("div");
    group.append(textNode("dt", humanize(key)), textNode("dd", value.toLocaleString()));
    el("public-metrics").append(group);
  }
  const cases = Array.isArray(run?.cases) ? run.cases : [];
  el("public-cases").hidden = !cases.length;
  // Preserve open evidence sections across polling updates.
  const open = new Set([...el("public-cases").querySelectorAll("details[open]")].map((node) => node.dataset.caseId));
  el("public-cases").replaceChildren();
  for (const item of cases) {
    const detail = document.createElement("details"); detail.className = "public-case";
    detail.dataset.caseId = String(item.id); detail.open = open.has(String(item.id));
    const heading = document.createElement("summary");
    const badge = document.createElement("span"); status(badge, item.status);
    heading.append(badge, textNode("span", item.label || item.id));
    detail.append(heading, textNode("p", item.summary || "Collecting evidence…"));
    const evidence = textNode("pre", JSON.stringify(item.evidence || {}, null, 2)); evidence.tabIndex = 0;
    detail.append(evidence); el("public-cases").append(detail);
  }
  updateControl();
}

function schedulePublic() {
  clearTimeout(publicLab.timer);
  if (lab.session && publicLab.running && !document.hidden && !lab.stopped) publicLab.timer = setTimeout(refreshPublic, 800);
}

async function refreshPublic() {
  if (publicLab.fetching || lab.stopped || !lab.session) return;
  publicLab.fetching = true;
  try {
    const result = await request("/lab/api/public-state");
    if (!result || typeof result.available !== "boolean") throw new Error("The public test returned an invalid state.");
    publicLab.available = result.available;
    publicLab.run = result.run || null;
    publicLab.running = Boolean(result.running || publicLab.run?.status === "running");
    renderPublic();
    if (!result.available) publicMessage("The public catalog test is unavailable. Refresh after checking the local setup.", true);
    else if (publicLab.run?.error) publicMessage(publicLab.run.error, true);
    else if (publicLab.running) publicMessage("Reading the public US catalog and checking AFI’s cache. No account or write request is sent.");
    else if (publicFailed(publicLab.run)) publicMessage("The live test failed. Inspect its evidence below; no mock products are substituted.", true);
    else if (publicLab.run) publicMessage("Public catalog test complete. Results are from the test timestamp below; no private access or actions are enabled.");
    else publicMessage("Ready to test the live public US catalog for “runner”. No API key is needed.");
  } catch (error) {
    if (error.status === 401) signedOut();
    publicMessage(`${error.message || "The live catalog test could not be reached."} Use Refresh to reconnect.`, true);
  } finally { publicLab.fetching = false; updateControl(); schedulePublic(); }
}

async function startPublic() {
  if (!lab.session || !publicLab.available || publicLab.running || publicLab.submitting) return;
  publicLab.submitting = true;
  publicLab.run = null;
  renderPublic();
  publicMessage("Starting the read-only public catalog test…");
  let failure = null;
  try {
    const result = await request("/lab/api/public-runs", { method: "POST", headers: {
      "Content-Type": "application/json", "X-CSRF-Token": lab.session.csrf_token || "" }, body: "{}" });
    publicLab.run = result?.run || result;
    publicLab.running = true;
    renderPublic();
  } catch (error) {
    if (error.status === 401) signedOut();
    failure = error.status === 409 ? "Another test run is active. Wait for it to finish, then test the public catalog." : error.message || "The response was lost. Refresh to check whether the test started.";
  } finally {
    publicLab.submitting = false;
    await refreshPublic();
    if (failure && !publicLab.running) { publicLab.run = null; renderPublic(); publicMessage(failure, true); }
    updateControl();
  }
}

async function refreshAll() {
  await refresh();
  await refreshPublic();
}

el("test-public").addEventListener("click", startPublic);
refreshAll();
