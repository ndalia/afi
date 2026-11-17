// Unit checks for the sequential runner; no browser or external requests.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
class Node {
  constructor(text = '') { this.textContent = text; this.children = []; this.dataset = {}; }
  append(...nodes) { this.children.push(...nodes); }
  prepend(...nodes) { this.children.unshift(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  get firstChild() { return this.children[0]; }
  get lastChild() { return this.children.at(-1); }
  addEventListener() {}
}
const nodes = new Map();
const context = vm.createContext({
  console, setTimeout, URL, URLSearchParams, json: JSON.stringify, readableDate: value => value || "—", crypto: { randomUUID: () => 'random-test-id' },
  $: id => { if (!nodes.has(id)) nodes.set(id, new Node()); return nodes.get(id); },
  element: (tag, cls, text) => new Node(text),
  document: { querySelectorAll: () => [], createTextNode: text => new Node(text) }, window: { addEventListener() {} },
  state: { profile: 'alice', session: { agents: { alice: { token: 'fixture' } } } },
  can: () => true,
});
vm.runInContext(fs.readFileSync(path.join(__dirname, '../../gateway/static/websites.js'), 'utf8'), context);
vm.runInContext(`
const actualInspect = inspectWebsite;
const actualIngest = ingestWebsitePage;
let mode;
let reads;
let revoked;
let independent;
let inspectCalls;
let ingestCalls;
inspectWebsite = async () => {
  websiteTest.source = websiteTest.revision = null;
  inspectCalls += 1;
  const timeout = mode === "inspect_timeout" || (mode === "inspect_transient" && inspectCalls === 1);
  const tls = mode === "inspect_tls";
  websiteTest.website = { latest_inspection: { state: "completed", result: mode === "inspection" || timeout || tls ? "unreachable" : "reachable", http_status: mode === "http403" ? 403 : 200, error: timeout ? {code: "inspection_timeout"} : tls ? {code: "tls_verification_failed"} : null } };
};
ingestWebsitePage = async (temporary, htmlBudget) => {
  ingestCalls += 1;
  const timeout = mode === "ingest_timeout" || (mode === "ingest_transient" && ingestCalls === 1);
  websiteTest.source = { id: "temporary-" + ingestCalls };
  websiteTest.temporarySource = websiteTest.source;
  const fallback = mode === "fallback" && ingestCalls === 1;
  if (mode === "fallback" && ingestCalls > 1 && htmlBudget !== "linked_page") throw new Error("Fallback budget missing");
  websiteTest.revision = { id: "this-revision", state: mode === "ingestion" || fallback || timeout ? "ingestion_failed" : "preview", error: { code: timeout ? "inspection_timeout" : "page_too_large" }, title: "Welcome Acme", text: "Shipping reaches customers in four business days.", char_count: 48 };
};
publishWebsitePage = async () => { websiteTest.revision.state = "published"; };
retrieveWebsiteKnowledge = async (query) => {
  if (query.body.source_id !== websiteTest.source.id) throw new Error("Automatic read must be scoped to its temporary source");
  if (query.body.query.includes("Acme")) throw new Error("Generated query must use indexed body, not title");
  reads += 1;
  websiteTest.lastRetrieval = { cache: mode === "cache" || reads === 1 ? "miss" : "hit", context: { status: "answerable", audience: "customer", citations: [{ revision_id: mode === "citations" ? "unrelated" : "this-revision" }] } };
};
const runnerInspect = inspectWebsite;
async function scenario(value) {
  mode = value; reads = revoked = independent = inspectCalls = ingestCalls = 0;
  websiteTest.temporarySource = null;
  const summary = await runAllWebsiteTests("https://public.example/", "");
  return { summary, reads, revoked, independent, inspectCalls, ingestCalls, pendingCleanup: Boolean(websiteTest.temporarySource) };
}
`, context);
const transportStub = `api = async (url) => {
  if (url.endsWith("/revoke")) {
    if (mode === "cleanup") throw new Error("Cleanup transport failure");
    revoked += 1;
    return { state: "revoked" };
  }
  if (url === "/v1/knowledge/page-candidates") return { candidates: mode === "fallback" ? ["https://public.example/about"] : [], sampled_bytes: 1000 };
  if (url === "/v1/knowledge/retrieve") { independent += 1; return { status: "no_evidence", citations: [] }; }
  independent += 1;
  return { id: "blocked", latest_inspection: { state: "completed", result: "blocked_destination", http_status: null } };
};
`;
(async () => {
  const redirect = await vm.runInContext(`(async () => {
    const views = new Map();
    api = async (url, options) => {
      if (url === "/v1/websites") {
        const origin = new URL(options.body.url).origin;
        const view = { id: origin, origin, normalized_url: options.body.url, latest_inspection: { state: "completed", result: "reachable", http_status: 200, final_url: "https://www.company.example/help" } };
        views.set(origin, view);
        return view;
      }
      return [...views.values()].find(view => url.includes(view.id));
    };
    inspectWebsite = actualInspect;
    await actualInspect("https://company.example/help");
    return { origin: websiteTest.website.origin, page: $("website-page-url").value, registrations: views.size };
  })()`, context);
  assert.equal(redirect.origin, 'https://www.company.example');
  assert.equal(redirect.page, 'https://www.company.example/help');
  assert.equal(redirect.registrations, 2);

  const reuse = await vm.runInContext(`(async () => {
    let creates = 0, refreshes = 0, manualSource = null;
    let source = { id: "manual", kind: "website_page", state: "published", website_id: "site", url: "https://company.example/help", latest_revision_id: "revision", published_revision_id: "previous" };
    websiteTest.website = { id: "site" };
    $("website-page-url").value = source.url;
    api = async (url, options = {}) => {
      if (url.endsWith("/revisions/revision")) return { number: 2, state: "preview", text: "Updated shipping takes two days.", char_count: 31 };
      if (url.endsWith("/refresh")) { refreshes += 1; return source; }
      if (url.startsWith("/v1/knowledge/sources?")) return {sources: manualSource ? [manualSource] : []};
      if (url === "/v1/knowledge/sources") {
        creates += 1; source = { ...source, id: creates === 1 ? "manual" : "temporary" };
        if (creates === 1) manualSource = source;
        return source;
      }
      return source;
    };
    await actualIngest();
    websiteTest.source = websiteTest.revision = null;
    await actualIngest();
    await actualIngest(true);
    await actualIngest(true);
    return { creates, refreshes, curated: manualSource.id, temporary: websiteTest.temporarySource.id };
  })()`, context);
  assert.equal(reuse.creates, 2, 'one manual source plus an isolated temporary source');
  assert.equal(reuse.refreshes, 2, 'manual reinspection and temporary retry each refresh their own source');
  assert.equal(reuse.curated, 'manual');
  assert.equal(reuse.temporary, 'temporary');

  const selected = await vm.runInContext(`(async () => {
    const choices = ["one", "two"].map(id => ({id, url: "https://company.example/help", title: id, latest_revision_id: "revision"}));
    websiteTest.website = {id: "site"};
    $("website-page-url").value = choices[0].url;
    let refreshed;
    api = async (url) => {
      if (url.includes("?")) return {sources: choices};
      if (url.endsWith("/refresh")) { refreshed = url; return choices[1]; }
      return {number: 2, state: "preview", text: "Customer knowledge", char_count: 18};
    };
    let refused = false;
    try { await actualIngest(); } catch (error) { refused = error.message.includes("Multiple customer"); }
    $("website-source-choice").value = "two";
    await actualIngest();
    return {refused, refreshed};
  })()`, context);
  assert.equal(selected.refused, true);
  assert.ok(selected.refreshed.includes('/two/refresh'));

  const budgets = await vm.runInContext(`(async () => {
    const budgets = [];
    websiteTest.fallbackURL = "https://company.example/about";
    websiteTest.website = { id: "site" };
    api = async (url, options = {}) => {
      if (url.includes("/revisions/")) return {number: 1, state: "preview", text: "About the company", char_count: 17};
      if (!options.method) return {sources: []};
      budgets.push(options.body.html_budget);
      return {id: "retained", url: options.body.url, latest_revision_id: "revision"};
    };
    $("website-page-url").value = websiteTest.fallbackURL;
    await actualIngest();
    $("website-page-url").value = "https://company.example/other";
    await actualIngest();
    return budgets;
  })()`, context);
  assert.deepEqual(Array.from(budgets), ['linked_page', 'standard']);

  // Restore the runner transport stub after the focused real-function checks.
  vm.runInContext(transportStub + "\ninspectWebsite = runnerInspect;", context);
  for (const [mode, summary] of [
    ['success', '8 passed · 0 failed · 0 skipped'],
    ['fallback', '8 passed · 0 failed · 0 skipped'],
    ['ingestion', '4 passed · 1 failed · 3 skipped'],
    ['inspection', '2 passed · 1 failed · 5 skipped'],
    ['citations', '6 passed · 1 failed · 1 skipped'],
    ['cache', '7 passed · 1 failed · 0 skipped'],
    ['cleanup', '7 passed · 1 failed · 0 skipped'],
    ['inspect_transient', '8 passed · 0 failed · 0 skipped'],
    ['ingest_transient', '8 passed · 0 failed · 0 skipped'],
    ['inspect_tls', '2 passed · 1 failed · 5 skipped'],
    ['http403', '2 passed · 1 failed · 5 skipped'],
    ['inspect_timeout', '2 passed · 1 failed · 5 skipped'],
    ['ingest_timeout', '4 passed · 1 failed · 3 skipped'],
  ]) {
    const result = await vm.runInContext(`scenario(${JSON.stringify(mode)})`, context);
    assert.equal(result.summary, summary, mode);
    assert.ok(result.independent >= 2, mode + ': independent failures still checked');
    assert.equal(result.revoked, ['inspection', 'inspect_tls', 'http403', 'inspect_timeout', 'cleanup'].includes(mode) ? 0 : mode === 'fallback' ? 2 : 1, mode);
    assert.equal(result.pendingCleanup, mode === 'cleanup', mode);
    assert.equal(result.inspectCalls, ['inspect_transient', 'inspect_timeout'].includes(mode) ? 2 : 1, mode + ': bounded inspection retry');
    if (['ingest_transient', 'ingest_timeout'].includes(mode)) assert.equal(result.ingestCalls, 2);
    if (mode === 'ingestion') assert.equal(result.ingestCalls, 1, 'size failures are not retried');
    if (mode === 'success') {
      assert.equal(vm.runInContext('websiteQuestionForRun()', context), '', 'generated question must not carry into another URL');
      vm.runInContext('$("website-question").value = "A custom question";', context);
      assert.equal(vm.runInContext('websiteQuestionForRun()', context), 'A custom question');
    }
    if (mode === 'cleanup') {
      await assert.rejects(vm.runInContext('runAllWebsiteTests("https://public.example/", "")', context), /Retry cleanup/);
      await vm.runInContext('mode = "success"; cleanupWebsiteTestSource()', context);
      assert.equal(vm.runInContext('websiteTest.temporarySource', context), null);
    }
  }
  console.log('Runner checks passed: success, dependency skips, citations, measured cache, cleanup, retry, redirects and source reuse.');
})().catch(error => { console.error(error); process.exitCode = 1; });
