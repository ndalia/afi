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
  get lastChild() { return this.children.at(-1); }
  addEventListener() {}
}
const nodes = new Map();
const context = vm.createContext({
  console, setTimeout, URL, json: JSON.stringify, readableDate: value => value || "—", crypto: { randomUUID: () => 'random-test-id' },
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
inspectWebsite = async () => {
  websiteTest.source = websiteTest.revision = null;
  websiteTest.website = { latest_inspection: { state: "completed", result: mode === "inspection" ? "unreachable" : "reachable", http_status: 200 } };
};
ingestWebsitePage = async () => {
  websiteTest.source = { id: "temporary" };
  websiteTest.revision = { id: "this-revision", state: mode === "ingestion" ? "ingestion_failed" : "preview", error: { code: "page_too_large" }, text: "Shipping reaches customers in four business days.", char_count: 48 };
};
publishWebsitePage = async () => { websiteTest.revision.state = "published"; };
retrieveWebsiteKnowledge = async () => {
  reads += 1;
  websiteTest.lastRetrieval = { cache: mode === "cache" || reads === 1 ? "miss" : "hit", context: { status: "answerable", audience: "customer", citations: [{ revision_id: mode === "citations" ? "unrelated" : "this-revision" }] } };
};
const runnerInspect = inspectWebsite;
async function scenario(value) {
  mode = value; reads = revoked = independent = 0;
  websiteTest.temporarySource = null;
  const summary = await runAllWebsiteTests("https://public.example/", "");
  return { summary, reads, revoked, independent, pendingCleanup: Boolean(websiteTest.temporarySource) };
}
`, context);
const transportStub = `api = async (url) => {
  if (url.endsWith("/revoke")) {
    if (mode === "cleanup") throw new Error("Cleanup transport failure");
    revoked += 1;
    return { state: "revoked" };
  }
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
    let creates = 0, refreshes = 0;
    const source = { id: "manual", kind: "website_page", state: "published", website_id: "site", url: "https://company.example/help", latest_revision_id: "revision", published_revision_id: "previous" };
    websiteTest.website = { id: "site" };
    $("website-page-url").value = source.url;
    api = async (url, options = {}) => {
      if (url.endsWith("/revisions/revision")) return { number: 2, state: "preview", text: "Updated shipping takes two days.", char_count: 31 };
      if (url.endsWith("/refresh")) { refreshes += 1; return source; }
      if (url === "/v1/knowledge/sources") {
        if (options.method === "POST") { creates += 1; return source; }
        return { sources: [] };
      }
      return source;
    };
    await actualIngest();
    websiteTest.source = websiteTest.revision = null;
    await actualIngest();
    await actualIngest(true);
    return { creates, refreshes };
  })()`, context);
  assert.equal(reuse.creates, 2, 'one manual source plus an isolated temporary source');
  assert.equal(reuse.refreshes, 1, 'manual reinspection refreshes its existing source');

  // Restore the runner transport stub after the focused real-function checks.
  vm.runInContext(transportStub + "\ninspectWebsite = runnerInspect;", context);
  for (const [mode, summary] of [
    ['success', '8 passed · 0 failed · 0 skipped'],
    ['ingestion', '4 passed · 1 failed · 3 skipped'],
    ['inspection', '2 passed · 1 failed · 5 skipped'],
    ['citations', '6 passed · 1 failed · 1 skipped'],
    ['cache', '7 passed · 1 failed · 0 skipped'],
    ['cleanup', '7 passed · 1 failed · 0 skipped'],
  ]) {
    const result = await vm.runInContext(`scenario(${JSON.stringify(mode)})`, context);
    assert.equal(result.summary, summary, mode);
    assert.ok(result.independent >= 2, mode + ': independent failures still checked');
    assert.equal(result.revoked, ['inspection', 'cleanup'].includes(mode) ? 0 : 1, mode);
    assert.equal(result.pendingCleanup, mode === 'cleanup', mode);
    if (mode === 'cleanup') {
      await assert.rejects(vm.runInContext('runAllWebsiteTests("https://public.example/", "")', context), /Retry cleanup/);
      await vm.runInContext('mode = "success"; cleanupWebsiteTestSource()', context);
      assert.equal(vm.runInContext('websiteTest.temporarySource', context), null);
    }
  }
  console.log('Runner checks passed: success, dependency skips, citations, measured cache, cleanup, retry, redirects and source reuse.');
})().catch(error => { console.error(error); process.exitCode = 1; });
