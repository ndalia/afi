"use strict";

// Keep test state in this tab; the existing services own authorization and persistence.
const websiteTest = { website: null, source: null, revision: null, lastQuery: null, busy: false };

function websiteHistory(action, outcome) {
  const item = element("li");
  item.append(element("strong", "", action), document.createTextNode(` · ${outcome} · ${new Date().toLocaleTimeString()}`));
  $("website-history").prepend(item);
}

function websiteButtons() {
  document.querySelectorAll("#page-websites button").forEach((button) => { button.disabled = websiteTest.busy; });
  $("website-ingest").disabled = websiteTest.busy || !["reachable", "integration_candidate"].includes(websiteTest.website?.latest_inspection.result) || !can("knowledge_publisher");
  $("website-publish").disabled = websiteTest.busy || websiteTest.revision?.state !== "preview" || !can("knowledge_publisher");
  $("website-repeat").disabled = websiteTest.busy || !websiteTest.lastQuery;
}

async function websiteAction(label, action) {
  if (websiteTest.busy) return;
  websiteTest.busy = true;
  websiteButtons();
  $("website-message").textContent = `${label}…`;
  $("website-message").classList.remove("error");
  try {
    const outcome = await action();
    $("website-message").textContent = outcome;
    websiteHistory(label, outcome);
  } catch (error) {
    const code = error.data?.detail?.code;
    const message = `${code ? `${code}: ` : ""}${error.message}`;
    $("website-message").textContent = message;
    $("website-message").classList.add("error");
    websiteHistory(label, message);
  } finally {
    websiteTest.busy = false;
    websiteButtons();
  }
}

function websiteDetails(label, value) {
  const details = element("details", "public-details");
  details.append(element("summary", "", label), element("pre", "json-output", json(value)));
  return details;
}

function renderWebsiteInspection(view) {
  const inspection = view.latest_inspection;
  const box = $("website-inspection");
  box.replaceChildren(element("h3", "", `${inspection.state} · ${inspection.result || "Waiting for inspection"}`));
  box.append(element("p", "", `${inspection.title || view.normalized_url} · HTTP ${inspection.http_status || "—"} · ${inspection.duration_ms ?? "—"} ms`));
  if (inspection.error) box.append(element("p", "error", `${inspection.error.code}: ${inspection.error.message}`));
  if (inspection.content_truncated) box.append(element("p", "", "Inspection sampled the first 64 KiB; full-page knowledge ingestion may be refused."));
  box.append(element("p", "field-hint", "Public inspection only. Private access: no. External writes: not enabled."), websiteDetails("Inspection evidence and checks not performed", view));
}

async function inspectWebsite(url) {
  websiteTest.website = websiteTest.source = websiteTest.revision = null;
  $("website-preview").replaceChildren();
  $("website-publication").textContent = "No page published in this test.";
  $("website-inspection").replaceChildren();
  $("website-page-url").value = "";
  let view = await api("/v1/websites", { method: "POST", body: { url } });
  websiteTest.website = view;
  // Existing registrations are explicitly re-inspected; no stale success is presented as a new test.
  if (view.latest_inspection.state === "completed" || view.latest_inspection.state === "interrupted") {
    view = await api(`/v1/websites/${view.id}/inspections`, { method: "POST", body: {} });
  }
  for (let attempt = 0; attempt < 40; attempt += 1) {
    websiteTest.website = view;
    renderWebsiteInspection(view);
    if (["completed", "interrupted"].includes(view.latest_inspection.state)) {
      $("website-page-url").value = view.latest_inspection.final_url || view.normalized_url;
      return `Inspection ${view.latest_inspection.result || view.latest_inspection.state}.`;
    }
    await new Promise((resolve) => setTimeout(resolve, 500));
    view = await api(`/v1/websites/${view.id}`);
  }
  return "Inspection is still running. Inspect again to check its current state.";
}

async function ingestWebsitePage() {
  const url = $("website-page-url").value.trim();
  const existing = websiteTest.source;
  websiteTest.revision = null;
  $("website-preview").replaceChildren();
  const source = existing?.url === url
    ? await api(`/v1/knowledge/sources/${existing.id}/refresh`, { method: "POST", body: {} })
    : await api("/v1/knowledge/sources", { method: "POST", body: {
      kind: "website_page", title: `Public website test: ${url}`.slice(0, 200), category: "company_profile",
      audience: "customer", website_id: websiteTest.website.id, url, max_age_seconds: 3600,
    } });
  websiteTest.source = source;
  const revision = await api(`/v1/knowledge/sources/${source.id}/revisions/${source.latest_revision_id}`);
  websiteTest.revision = revision;
  const preview = $("website-preview");
  preview.append(element("h3", "", `Revision ${revision.number} · ${revision.state}`));
  if (revision.error) {
    preview.append(element("p", "error", `${revision.error.code}: ${revision.error.message}`));
    const advice = revision.error.code === "page_too_large"
      ? "Try a smaller HTML page on the same origin."
      : "Check the failure details, then retry or choose another page on the same origin.";
    return `Ingestion failed: ${revision.error.code}. ${advice}`;
  }
  preview.append(element("p", "", `${revision.char_count} characters · Retrieved ${readableDate(revision.retrieved_at)} · Expires ${readableDate(revision.expires_at)}`), element("pre", "public-preview", revision.text || ""), websiteDetails("Ingestion evidence", revision));
  $("website-publication").textContent = source.published_revision_id
    ? "A previous revision remains published until you publish this preview."
    : "Preview only. This content is not yet retrievable.";
  return "Page ingested. Review the preview before publishing.";
}

async function publishWebsitePage() {
  const source = websiteTest.source;
  const revision = websiteTest.revision;
  const published = await api(`/v1/knowledge/sources/${source.id}/revisions/${revision.id}/publish`, {
    method: "POST", body: { expected_published_revision_id: source.published_revision_id },
  });
  websiteTest.source = published;
  websiteTest.revision = { ...revision, state: "published" };
  $("website-preview").querySelector("h3").textContent = `Revision ${revision.number} · published`;
  $("website-publication").textContent = `Published revision ${revision.number} to this local workspace. Customer agents may now retrieve it.`;
  return "Reviewed page published locally. No external action was performed.";
}

function safeCitationLink(citation) {
  try {
    const url = new URL(citation.url);
    if (url.protocol !== "https:" || url.username || url.password) throw new Error("Not a public HTTPS citation");
    const link = element("a", "text-link", citation.url);
    link.href = url.href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    return link;
  } catch {
    return element("span", "", citation.url || citation.document_name || "Document source");
  }
}

async function retrieveWebsiteKnowledge(query) {
  $("website-answer").replaceChildren();
  const response = await api("/v1/knowledge/retrieve", {
    method: "POST", role: query.role, body: query.body, includeResponse: true,
  });
  websiteTest.lastQuery = query;
  const context = response.data;
  const cache = response.headers.get("X-AFI-Knowledge-Cache") || "not reported";
  const box = $("website-answer");
  box.replaceChildren(element("h3", "", `${context.status} · Knowledge cache: ${cache}`));
  box.append(element("p", "", `${context.audience} view · ${context.next_step.reason}`));
  if (!context.passages.length) box.append(element("p", "", "No matching published evidence. Preview pages are excluded. Try a question using words from the published page."));
  for (const passage of context.passages) {
    const citation = context.citations.find((item) => item.citation_id === passage.citation_id);
    const result = element("article", "public-citation");
    result.append(element("p", "", passage.text));
    if (citation) result.append(safeCitationLink(citation), element("p", "field-hint", `${citation.freshness} · Revision ${citation.revision_number} · Retrieved ${readableDate(citation.retrieved_at)} · Expires ${readableDate(citation.expires_at)}`));
    box.append(result);
  }
  box.append(element("p", "field-hint", "These are retrieved passages, not a model-generated answer or proof of a private account connection."), websiteDetails("Citations, hashes and retrieval evidence", context));
  return `Retrieval ${context.status}; knowledge cache ${cache}.`;
}

$("website-inspect-form").addEventListener("submit", (event) => {
  event.preventDefault();
  websiteAction("Inspect website", () => inspectWebsite($("website-url").value.trim()));
});
$("website-blocked").addEventListener("click", () => {
  $("website-url").value = "https://127.0.0.1/";
  websiteAction("Blocked destination test", () => inspectWebsite($("website-url").value));
});
$("website-ingest-form").addEventListener("submit", (event) => {
  event.preventDefault();
  websiteAction("Ingest page", ingestWebsitePage);
});
$("website-publish").addEventListener("click", () => websiteAction("Publish page", publishWebsitePage));
$("website-query-form").addEventListener("submit", (event) => {
  event.preventDefault();
  websiteAction("Retrieve knowledge", () => retrieveWebsiteKnowledge({ role: $("website-reader").value, body: { query: $("website-question").value.trim(), max_results: 4, max_chars: 2400 } }));
});
$("website-repeat").addEventListener("click", () => websiteAction("Repeat query", () => retrieveWebsiteKnowledge(websiteTest.lastQuery)));
$("website-no-evidence").addEventListener("click", () => {
  $("website-question").value = `unmatched-${crypto.randomUUID()}`;
  websiteAction("No evidence test", () => retrieveWebsiteKnowledge({ role: $("website-reader").value, body: { query: $("website-question").value } }));
});
window.addEventListener("hashchange", websiteButtons);
websiteButtons();
