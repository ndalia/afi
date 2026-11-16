// Unit checks for the sequential runner; no browser or external requests.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
class Node {
  constructor(text = '') { this.textContent = text; this.children = []; this.dataset = {}; }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  get lastChild() { return this.children.at(-1); }
  addEventListener() {}
}
const nodes = new Map();
const context = vm.createContext({
  console, setTimeout, crypto: { randomUUID: () => 'random-test-id' },
  $: id => { if (!nodes.has(id)) nodes.set(id, new Node()); return nodes.get(id); },
  element: (tag, cls, text) => new Node(text),
  document: { querySelectorAll: () => [] }, window: { addEventListener() {} },
  state: { profile: 'alice', session: { agents: { alice: { token: 'fixture' } } } },
  can: () => true,
});
vm.runInContext(fs.readFileSync(path.join(__dirname, '../../gateway/static/websites.js'), 'utf8'), context);
vm.runInContext(`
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
api = async (url) => {
  if (url.endsWith("/revoke")) {
    if (mode === "cleanup") throw new Error("Cleanup transport failure");
    revoked += 1;
    return { state: "revoked" };
  }
  if (url === "/v1/knowledge/retrieve") { independent += 1; return { status: "no_evidence", citations: [] }; }
  independent += 1;
  return { id: "blocked", latest_inspection: { state: "completed", result: "blocked_destination", http_status: null } };
};
async function scenario(value) {
  mode = value; reads = revoked = independent = 0;
  websiteTest.temporarySource = null;
  const summary = await runAllWebsiteTests("https://public.example/", "");
  return { summary, reads, revoked, independent, pendingCleanup: Boolean(websiteTest.temporarySource) };
}
`, context);
(async () => {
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
  console.log('Runner checks passed: success, dependency skips, citations, measured cache, cleanup and retry.');
})().catch(error => { console.error(error); process.exitCode = 1; });
