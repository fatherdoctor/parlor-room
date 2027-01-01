// The rows "Load earlier" brought back stay across a snapshot that brings a change. A row with no timestamp — Codex
// sends such a row when it does not know the turn's start (tests/test_codex_adapter.py) — must not go just because
// the week filter compares a time it does not have.

const assert = require("node:assert/strict");
const vm = require("node:vm");

const { declarations } = require("./web_source.js");
const code = declarations(["STALL_MS", "STALE_DRAFT", "selectSession", "connectSession"]);

const WEEK = 7 * 86400;
const NOW = 1_700_000_000; // seconds; the environment's clock is fixed, so the week's edge is exact.

// One run: open a chat, take one snapshot, then put `older` (what "Load earlier" brought) into the state, then a
// second snapshot whose live `live` events bring a change. Returns the ids that stayed in `older`.
function kept(older, live) {
  const state = { draft: "", events: [], pending: [], resolved: new Set() };
  let stream;
  const env = {
    source: null, active: null, document: { hidden: false }, message: { value: "" },
    sessions: [{ id: "codex", label: "Codex" }], states: new Map([["codex", state]]),
    drawer: { close() {} }, approvals: { replaceChildren() {} }, element: () => ({}),
    renderFooter() {}, renderSessions() {}, renderEvents() {}, request: async () => ({}),
    rememberSession() {},
    Date: { now: () => NOW * 1000 },
    setTimeout() { return 1; }, clearTimeout() {},
    EventSource: class {
      constructor() { this.listeners = {}; stream = this; }
      close() {}
      addEventListener(name, fn) { this.listeners[name] = fn; }
    },
  };
  vm.createContext(env);
  vm.runInContext(code + '\nselectSession("codex");', env);
  const say = events => stream.listeners.snapshot({
    data: JSON.stringify({ status: "Connected", send: true, generation: "same", earlier: "c", events }) });
  // Both reads have one row in common: without one the older rows go, as there can be a hole (test_turn_controls.js).
  const shared = { id: "shared" };
  say([shared]);
  state.older = older;
  say([shared, ...live]);
  return Array.from(state.older, item => item.id);
}

const cases = [
  // A row without a time stays: this is the finding. Before the fix the comparison dropped it.
  ["a row with no timestamp stays", [{ id: "a" }], [{ id: "b" }], ["a"]],
  // A row with a time inside the week stays, before and after the fix alike.
  ["a row from a minute ago stays", [{ id: "a", timestamp: NOW - 60 }], [{ id: "b" }], ["a"]],
  ["a row at the end of the week stays", [{ id: "a", timestamp: NOW - WEEK + 1 }], [{ id: "b" }], ["a"]],
  // A row older than a week still goes.
  ["a row older than a week goes", [{ id: "a", timestamp: NOW - WEEK - 1 }], [{ id: "b" }], []],
  // A row that is live in the new snapshot is not kept twice, with or without a time.
  ["a live row is not kept twice", [{ id: "a" }, { id: "b", timestamp: NOW - 60 }], [{ id: "b" }, { id: "c" }], ["a"]],
  ["a live row without a time is not kept twice", [{ id: "a" }, { id: "b" }], [{ id: "b" }], ["a"]],
  // The empty cases keep working.
  ["an empty older list stays empty", [], [{ id: "b" }], []],
  ["a live snapshot with no older rows keeps none", [], [], []],
];
for (const [name, older, live, expected] of cases) {
  assert.deepEqual(kept(older, live), expected, name);
}
console.log("OK");
