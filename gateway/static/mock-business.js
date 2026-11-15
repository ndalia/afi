"use strict";

const merchant = { data: null, view: "products", query: "", customer: "", loading: false };
const element = (id) => document.getElementById(id);
const runID = new URLSearchParams(window.location.search).get("run_id");

function make(tag, text, className) {
  const item = document.createElement(tag);
  if (text !== undefined) item.textContent = text;
  if (className) item.className = className;
  return item;
}

function money(cents, currency = "USD") {
  if (!Number.isFinite(Number(cents))) return "—";
  try { return new Intl.NumberFormat(undefined, { style: "currency", currency }).format(Number(cents) / 100); }
  catch { return `${(Number(cents) / 100).toFixed(2)} ${currency}`; }
}

function inspect(record, title) {
  element("record-title").textContent = title;
  element("record-json").textContent = JSON.stringify(record, null, 2);
  element("record-dialog").showModal();
}

function details(record, title) {
  const button = make("button", "Inspect record", "text-button");
  button.type = "button";
  button.setAttribute("aria-label", `Inspect ${title}`);
  button.addEventListener("click", () => inspect(record, title));
  return button;
}

function product(record) {
  const article = make("article", undefined, "product");
  const visual = make("div", undefined, "product-visual");
  visual.setAttribute("aria-hidden", "true");
  const bottle = make("div", undefined, "bottle");
  const label = make("div", "maison", "bottle-label");
  label.append(make("small", "LOCAL FIXTURE"));
  bottle.append(label);
  visual.append(bottle);
  const heading = make("div", undefined, "product-info");
  heading.append(make("h3", record.name || record.id), make("span", money(record.price_cents, record.currency), "price"));
  const bottom = make("div", undefined, "product-bottom");
  bottom.append(make("span", `${record.inventory ?? "—"} units in fixture inventory`), details(record, record.name || record.id));
  article.append(visual, heading, make("p", record.description || "Fictional catalog product.", "description"), bottom);
  return article;
}

function row(record, type) {
  const item = make("tr");
  const id = record.id || record.return_id || "—";
  const values = type === "orders"
    ? [id, record.customer_id || "—", record.status || "—", money(record.total_cents, record.currency)]
    : [id, record.order_id || "—", record.customer_id || "—", record.status || "—"];
  values.forEach((value, index) => {
    const cell = make("td");
    if ((type === "orders" && index === 2) || (type === "returns" && index === 3)) cell.append(make("span", value, "status"));
    else cell.textContent = value;
    item.append(cell);
  });
  const action = make("td");
  action.append(details(record, id));
  item.append(action);
  return item;
}

function render() {
  if (!merchant.data) return;
  const source = merchant.data[merchant.view] || [];
  const filtered = source.filter((record) => {
    if (merchant.view === "orders" && merchant.customer && record.customer_id !== merchant.customer) return false;
    const fields = [record.id, record.return_id, record.name, record.description, record.customer_id,
      record.order_id, record.status, record.operation_key];
    return fields.some((value) => String(value || "").toLowerCase().includes(merchant.query));
  });
  for (const name of ["products", "orders", "returns"]) {
    element(`${name}-view`).hidden = name !== merchant.view;
    element(`${name}-count`).textContent = String(merchant.data[name].length);
  }
  element(merchant.view).replaceChildren(...filtered.map((record) => merchant.view === "products" ? product(record) : row(record, merchant.view)));
  element("empty").hidden = filtered.length !== 0;
  document.querySelectorAll("[data-view]").forEach((button) => {
    const selected = button.dataset.view === merchant.view;
    button.classList.toggle("active", selected);
    button.setAttribute("aria-pressed", String(selected));
  });
}

async function loadBusiness() {
  if (merchant.loading) return;
  merchant.loading = true;
  element("refresh").disabled = true;
  element("error").hidden = true;
  element("workspace").setAttribute("aria-busy", "true");
  try {
    const query = runID ? `?${new URLSearchParams({ run_id: runID })}` : "";
    const response = await fetch(`/lab/api/business${query}`, { credentials: "same-origin", headers: { Accept: "application/json" }, cache: "no-store" });
    if (response.status === 401) {
      merchant.data = null;
      element("business").hidden = true;
      element("sign-in").hidden = false;
      element("source").textContent = "Operator sign-in required";
      return;
    }
    if (!response.ok) throw new Error(`Merchant records unavailable (${response.status}). Open the scenario dashboard or refresh to retry.`);
    const payload = await response.json();
    const snapshot = payload.business || payload;
    if (!["products", "orders", "returns"].every((name) => Array.isArray(snapshot[name]))) throw new Error("The merchant snapshot was incomplete. Refresh to retry.");
    merchant.data = snapshot;
    const actualRun = payload.run_id || runID;
    element("source").textContent = actualRun ? `Scenario run ${actualRun} · recorded merchant snapshot` : "Local merchant · separate fixture database";
    element("updated").textContent = `Loaded ${new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}`;
    const customers = [...new Set(snapshot.orders.map((record) => record.customer_id).filter(Boolean))].sort();
    const filter = element("customer-filter");
    const all = make("option", "All fixture customers");
    all.value = "";
    filter.replaceChildren(all, ...customers.map((id) => { const option = make("option", id); option.value = id; return option; }));
    if (!customers.includes(merchant.customer)) merchant.customer = "";
    filter.value = merchant.customer;
    element("sign-in").hidden = true;
    element("business").hidden = false;
    if (actualRun) element("back-to-run").href = `/lab?${new URLSearchParams({ run_id: actualRun })}`;
    render();
  } catch (error) {
    element("error").textContent = error.message || "Could not load merchant records. Refresh to retry.";
    element("error").hidden = false;
    element("source").textContent = merchant.data ? "Refresh failed · showing the previously loaded snapshot" : "Merchant unavailable";
  } finally {
    merchant.loading = false;
    element("refresh").disabled = false;
    element("workspace").setAttribute("aria-busy", "false");
  }
}

document.querySelectorAll("[data-view]").forEach((button) => button.addEventListener("click", () => { merchant.view = button.dataset.view; render(); }));
element("search").addEventListener("input", (event) => { merchant.query = event.target.value.toLowerCase().trim(); render(); });
element("customer-filter").addEventListener("change", (event) => { merchant.customer = event.target.value; render(); });
element("refresh").addEventListener("click", loadBusiness);
element("close-record").addEventListener("click", () => element("record-dialog").close());
loadBusiness();
