// Playground form behavior, run against gateway/static/app.js with a minimal DOM stub.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const source = readFileSync(new URL("../../gateway/static/app.js", import.meta.url), "utf8");
const PRESET_NAMES = ["search", "track", "return", "expired", "ownership", "missing", "timeout"];

function stubElement(dataset = {}) {
  const listeners = {};
  return {
    value: "", textContent: "", hidden: false, disabled: false, dataset,
    classList: { toggle() {}, add() {}, remove() {} },
    addEventListener(type, listener) { (listeners[type] ||= []).push(listener); },
    dispatch(type) { for (const listener of listeners[type] || []) listener({ preventDefault() {} }); },
    setAttribute() {}, removeAttribute() {}, replaceChildren() {}, append() {}, focus() {}, close() {},
  };
}

function loadPlayground() {
  const elements = new Map();
  const presetButtons = PRESET_NAMES.map((preset) => stubElement({ preset }));
  const document = {
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, stubElement());
      return elements.get(id);
    },
    querySelectorAll(selector) { return selector === "[data-preset]" ? presetButtons : []; },
    createElement: () => stubElement(),
    createTextNode: () => ({}),
    title: "",
  };
  const fetch = async () => ({ ok: true, status: 200, json: async () => ({ items: [], capabilities: [] }) });
  const context = vm.createContext({
    document, fetch, crypto: globalThis.crypto, console, setTimeout,
    window: { location: { hash: "#playground" }, addEventListener() {} },
  });
  vm.runInContext(source, context);
  const $ = (id) => document.getElementById(id);
  return {
    $,
    profile: () => vm.runInContext("state.profile", context),
    input: () => JSON.parse($("request-input").value),
    selectProfile(profile) { $("agent-profile").value = profile; $("agent-profile").dispatch("change"); },
    selectCapability(capability) { $("capability").value = capability; $("capability").dispatch("change"); },
    clickScenario(name) { presetButtons.find((button) => button.dataset.preset === name).dispatch("click"); },
  };
}

test("changing the capability as Bob fills in Bob's own order", () => {
  const playground = loadPlayground();
  playground.selectProfile("other");
  playground.selectCapability("orders.track");
  assert.equal(playground.profile(), "other");
  assert.deepEqual(playground.input(), { order_id: "ord_2001" });
  playground.selectCapability("returns.create");
  assert.deepEqual(playground.input(), { order_id: "ord_2001", reason: "Wrong item" });
});

test("changing the capability as Alice still fills in Alice's order", () => {
  const playground = loadPlayground();
  playground.selectCapability("orders.track");
  assert.equal(playground.profile(), "alice");
  assert.deepEqual(playground.input(), { order_id: "ord_1001" });
});

test("choosing a scenario keeps the selected identity", () => {
  const playground = loadPlayground();
  playground.selectProfile("other");
  for (const name of PRESET_NAMES) {
    playground.clickScenario(name);
    assert.equal(playground.profile(), "other", name);
    assert.equal(playground.$("agent-profile").value, "other", name);
  }
});

test("a scenario's order is the selected identity's own when it tests an authorized read", () => {
  const playground = loadPlayground();
  playground.selectProfile("other");
  playground.clickScenario("track");
  assert.deepEqual(playground.input(), { order_id: "ord_2001" });
  playground.clickScenario("ownership");
  assert.deepEqual(playground.input(), { order_id: "ord_1003" });
});
