"use strict";

// Keep test state in this tab; the existing services own authorization and persistence.
const websiteTest = { website: null, source: null, revision: null, lastQuery: null, lastRetrieval: null, generatedQuestion: null, temporarySource: null, fallbackURL: null, busy: false };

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
  $("website-run-all").disabled = websiteTest.busy || !can("knowledge_publisher");
  $("website-cleanup").hidden = !websiteTest.temporarySource;
  document.querySelectorAll("#page-websites input, #page-websites select").forEach((field) => { field.disabled = websiteTest.busy; });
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

async function inspectWebsite(url, originChanges = 0) {
  websiteTest.website = websiteTest.source = websiteTest.revision = null;
  websiteTest.fallbackURL = null;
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
      const finalURL = view.latest_inspection.final_url;
      if (finalURL && ["reachable", "integration_candidate"].includes(view.latest_inspection.result) && new URL(finalURL).origin !== view.origin) {
        if (originChanges >= 2) throw new Error("The site keeps changing origins; enter its final public URL directly.");
        websiteHistory("Redirect", `Inspecting final origin ${new URL(finalURL).origin} before ingestion`);
        return inspectWebsite(finalURL, originChanges + 1);
      }
      $("website-page-url").value = finalURL || view.normalized_url;
      return `Inspection ${view.latest_inspection.result || view.latest_inspection.state}.`;
    }
    await new Promise((resolve) => setTimeout(resolve, 500));
    view = await api(`/v1/websites/${view.id}`);
  }
  return "Inspection is still running. Inspect again to check its current state.";
}

async function ingestWebsitePage(temporary = false, htmlBudget = null) {
  const url = $("website-page-url").value.trim();
  // shortcut: the chosen budget is tab-local; persist it if retained-source editing needs reload support.
  htmlBudget ||= url === websiteTest.fallbackURL ? "linked_page" : "standard";
  const pageKey = `${websiteTest.website.id}:${new URL(url).href}`;
  let existing = temporary && websiteTest.temporarySource?.url === url ? websiteTest.temporarySource : null;
  if (!temporary) {
    const params = new URLSearchParams({website_id: websiteTest.website.id, url, audience: "customer", category: "company_profile"});
    const list = await api(`/v1/knowledge/sources?${params}`);
    const choices = $("website-source-choice");
    if (list.sources.length > 1) {
      if (choices.dataset.pageKey !== pageKey || !list.sources.some((source) => source.id === choices.value)) {
        choices.replaceChildren(element("option", "", "Choose a source to refresh"));
        choices.firstChild.value = "";
        for (const source of list.sources) {
          const option = element("option", "", `${source.title} · ${source.id}`);
          option.value = source.id;
          choices.append(option);
        }
        choices.dataset.pageKey = pageKey;
        choices.hidden = false;
        throw new Error("Multiple customer company-profile sources match. Choose the source to refresh, then ingest again.");
      }
      existing = list.sources.find((source) => source.id === choices.value);
    } else {
      existing = list.sources[0] || null;
      choices.hidden = true;
    }
  }
  websiteTest.revision = null;
  $("website-preview").replaceChildren();
  const source = existing
    ? await api(`/v1/knowledge/sources/${existing.id}/refresh`, { method: "POST", body: { html_budget: htmlBudget } })
    : await api("/v1/knowledge/sources", { method: "POST", body: {
      html_budget: htmlBudget, kind: "website_page", title: `Public website test: ${url}`.slice(0, 200), category: "company_profile",
      audience: "customer", website_id: websiteTest.website.id, url, max_age_seconds: 3600,
    } });
  websiteTest.source = source;
  if (temporary) websiteTest.temporarySource = source;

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

async function publishWebsitePage(reviewed = true) {
  const source = websiteTest.source;
  const revision = websiteTest.revision;
  const published = await api(`/v1/knowledge/sources/${source.id}/revisions/${revision.id}/publish`, {
    method: "POST", body: { expected_published_revision_id: source.published_revision_id },
  });
  websiteTest.source = published;
  websiteTest.revision = { ...revision, state: "published" };
  $("website-preview").querySelector("h3").textContent = `Revision ${revision.number} · published`;
  $("website-publication").textContent = `Published revision ${revision.number} to this local workspace. Customer agents may now retrieve it.`;
  return reviewed ? "Reviewed page published locally. No external action was performed." : "Test page published temporarily.";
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
  websiteTest.lastRetrieval = { context, cache };
  const box = $("website-answer");
  box.replaceChildren(element("h3", "", `${context.status} · Knowledge cache: ${cache}`));
  box.append(element("p", "", `${context.audience} view · ${context.next_step.reason}`));
  box.append(element("p", "field-hint", query.body.source_id ? "Read scope: this test source only." : "Read scope: published workspace knowledge."));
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

async function cleanupWebsiteTestSource() {
  const source = websiteTest.temporarySource;
  const revoked = await api(`/v1/knowledge/sources/${source.id}/revoke`, { method: "POST", body: { reason: "Run all tests completed; temporary public content removed" } });
  if (revoked.state !== "revoked") throw new Error("Source revocation was not confirmed");
  websiteTest.temporarySource = null;
  websiteTest.source = websiteTest.revision = websiteTest.lastQuery = null;
  $("website-preview").replaceChildren(element("p", "", "Temporary test source revoked; extracted preview removed."));
  $("website-publication").textContent = "Temporary test content revoked. Displayed citations are historical evidence from this run.";
  return "Temporary source revoked and its knowledge cache invalidated";
}

async function tryLinkedWebsitePage() {
  const original = $("website-page-url").value;
  const report = await api("/v1/knowledge/page-candidates", { method: "POST", body: { website_id: websiteTest.website.id, url: original } });
  const box = $("website-fallback");
  box.replaceChildren(element("h3", "", "Finding a smaller public page"), element("p", "", "Up to 3 same-origin links; 1 MiB HTML per fallback page; extracted text capped at 20,000 characters. No recursive crawl."), websiteDetails("Discovered links and sample limits", report));
  if (report.error) throw new Error(`Page discovery failed: ${report.error.code}`);
  for (const url of report.candidates.slice(0, 3)) {
    // Confirm cleanup before replacing the tracked temporary source.
    await cleanupWebsiteTestSource();
    $("website-page-url").value = url;
    $("website-message").textContent = `Trying linked page: ${url}`;
    await ingestWebsitePage(true, "linked_page");
    const revision = websiteTest.revision;
    box.append(element("p", "", `${url} — ${revision.state === "preview" ? "selected" : revision.error?.code || "failed"}`));
    websiteHistory("Linked page fallback", `${url} · ${revision.state}`);
    if (revision.state === "preview") {
      websiteTest.fallbackURL = url;
      return revision;
    }
  }
  throw new Error(report.candidates.length ? "No usable linked page within 3 attempts. Try a specific public content URL." : "No eligible same-origin content links found in the bounded sample. Try a specific public content URL.");
}

function transientWebsiteRead(code) {
  return ["inspection_timeout", "dns_unavailable", "website_unreachable"].includes(code);
}

function websiteQuestionForRun() {
  const value = $("website-question").value.trim();
  return value === websiteTest.generatedQuestion ? "" : value;
}

async function runAllWebsiteTests(url, question) {
  if (websiteTest.temporarySource) throw new Error("Retry cleanup of the previous test source before starting a new run.");
  const labels = ["Inspection", "Ingestion", "Temporary publication", "Citations", "Knowledge cache", "Blocked destination", "No matching evidence", "Test source cleanup"];
  const rows = new Map();
  $("website-run-results").hidden = false;
  $("website-run-checks").replaceChildren();
  $("website-run-summary").textContent = "Running read-only website checks…";
  $("website-answer").replaceChildren();
  $("website-fallback").replaceChildren();
  websiteTest.lastQuery = websiteTest.lastRetrieval = null;
  for (const label of labels) {
    const row = element("li");
    row.append(element("strong", "", label), element("span", "", " — Pending"));
    $("website-run-checks").append(row);
    rows.set(label, { row, status: "Pending" });
  }
  function result(label, status, detail) {
    const item = rows.get(label);
    item.status = status;
    item.row.lastChild.textContent = ` — ${status}${detail ? `: ${detail}` : ""}`;
    item.row.dataset.status = status;
  }
  async function check(label, action, skip) {
    if (skip) { result(label, "Skipped", skip); return false; }
    result(label, "Running");
    $("website-message").textContent = `Run all tests: ${label}…`;
    try {
      result(label, "Passed", await action());
      return true;
    } catch (error) {
      result(label, "Failed", error.message);
      return false;
    }
  }
  const role = state.session?.agents[state.profile]?.token ? "agent" : "operator";
  let query;
  try {
    const inspected = await check("Inspection", async () => {
      let inspection;
      let retried = false;
      for (let attempt = 0; attempt < 2; attempt += 1) {
        await inspectWebsite(url);
        inspection = websiteTest.website?.latest_inspection;
        if (attempt === 0 && inspection?.state === "completed" && transientWebsiteRead(inspection.error?.code)) {
          retried = true;
          websiteHistory("Retry inspection", inspection.error.code);
          continue;
        }
        break;
      }
      if (inspection?.state !== "completed" || !["reachable", "integration_candidate"].includes(inspection.result)) {
        throw new Error(inspection?.error?.code || inspection?.result || "Inspection did not complete");
      }
      if (inspection.http_status < 200 || inspection.http_status >= 300) throw new Error(`HTTP ${inspection.http_status}; the website did not allow a successful public read`);
      return `HTTP ${inspection.http_status}; ${inspection.result}${retried ? " (one read retry)" : ""}`;
    });
    const ingested = await check("Ingestion", async () => {
      let revision;
      let retried = false;
      for (let attempt = 0; attempt < 2; attempt += 1) {
        await ingestWebsitePage(true);
        revision = websiteTest.revision;
        if (attempt === 0 && revision?.state === "ingestion_failed" && transientWebsiteRead(revision.error?.code)) {
          retried = true;
          websiteHistory("Retry ingestion", revision.error.code);
          continue;
        }
        break;
      }
      if (revision?.state === "ingestion_failed" && revision.error?.code === "page_too_large") revision = await tryLinkedWebsitePage();
      if (revision?.state !== "preview") throw new Error(revision?.error?.code || "No usable preview");
      const suggested = revision.text.split("\n").find((line) => line.trim().length > 20 && !/cookie|subscribe|skip to|sign in/i.test(line));
      query = { role, body: { query: question || (suggested || revision.text.trim()).slice(0, 200), source_id: websiteTest.source.id, max_results: 8, max_chars: 4000 } };
      websiteTest.generatedQuestion = question ? null : query.body.query;
      $("website-question").value = query.body.query;
      $("website-reader").value = role;
      return `${revision.char_count} characters ingested${retried ? " (one read retry)" : ""}`;
    }, inspected ? null : "Inspection failed");
    const published = await check("Temporary publication", async () => {
      await publishWebsitePage(false);
      $("website-publication").textContent = "Temporarily published for this run; cleanup will revoke this source.";
      return "Published locally for this test only";
    }, ingested ? null : "Ingestion failed or was skipped");
    const cited = await check("Citations", async () => {
      await retrieveWebsiteKnowledge(query);
      const context = websiteTest.lastRetrieval.context;
      if (context.status !== "answerable" || !context.citations.some((citation) => citation.revision_id === websiteTest.revision.id)) {
        throw new Error("No answerable citation for this test revision; try a question using words from the page");
      }
      return `Test page cited in ${context.audience} view`;
    }, published ? null : "No test page was published");
    await check("Knowledge cache", async () => {
      // A minute-boundary cache expiry can make the first repeat miss; only a measured hit passes.
      for (let attempt = 0; attempt < 2; attempt += 1) {
        await retrieveWebsiteKnowledge(query);
        if (websiteTest.lastRetrieval.cache === "hit") return "Measured server cache hit on repeated query";
      }
      throw new Error("Server did not report a cache hit");
    }, cited ? null : "Citation check failed or was skipped");
    await check("Blocked destination", async () => {
      let view = await api("/v1/websites", { method: "POST", body: { url: "https://127.0.0.1/" } });
      if (["completed", "interrupted"].includes(view.latest_inspection.state)) {
        view = await api(`/v1/websites/${view.id}/inspections`, { method: "POST", body: {} });
      }
      for (let attempt = 0; attempt < 40 && ["queued", "running"].includes(view.latest_inspection.state); attempt += 1) {
        await new Promise((resolve) => setTimeout(resolve, 500));
        view = await api(`/v1/websites/${view.id}`);
      }
      if (view.latest_inspection.result !== "blocked_destination" || view.latest_inspection.http_status !== null) {
        throw new Error("Expected a private-address refusal before an HTTP response");
      }
      return "Private loopback address refused";
    });
    await check("No matching evidence", async () => {
      const context = await api("/v1/knowledge/retrieve", { method: "POST", role, body: { query: `unmatched-${crypto.randomUUID()}` } });
      if (context.status !== "no_evidence" || context.citations.length) throw new Error("Expected no evidence and no citations");
      return "Unmatched question returned no evidence";
    });
  } finally {
    websiteTest.temporarySource = websiteTest.source;
    const cleaned = await check("Test source cleanup", cleanupWebsiteTestSource, websiteTest.temporarySource ? null : "No source was created");
    if (!cleaned && websiteTest.temporarySource) $("website-publication").textContent = "Cleanup failed; test content may remain available. Use Retry test cleanup.";
    const counts = { Passed: 0, Failed: 0, Skipped: 0 };
    for (const item of rows.values()) if (item.status in counts) counts[item.status] += 1;
    $("website-run-summary").textContent = `${counts.Passed} passed · ${counts.Failed} failed · ${counts.Skipped} skipped`;
  }
  return $("website-run-summary").textContent;
}

$("website-cleanup").addEventListener("click", () => websiteAction("Retry test cleanup", cleanupWebsiteTestSource));
$("website-run-all").addEventListener("click", () => {
  if (!$("website-url").reportValidity()) return;
  const url = $("website-url").value.trim();
  const question = websiteQuestionForRun();
  websiteAction(`Run all tests: ${url}`, () => runAllWebsiteTests(url, question));
});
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
window.addEventListener("afi-session-change", websiteButtons);
websiteButtons();
