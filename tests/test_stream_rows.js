// Which rows of a chat stay on the page when a snapshot brings a change after "Load earlier".
const assert = require("node:assert/strict");
const vm = require("node:vm");

const { declarations } = require("./web_source.js");

const code = declarations(["STALL_MS", "STALE_DRAFT", "connectSession"]) + "\nconnectSession();";

// A chat with an open stream. `say` is a snapshot of the server with these rows.
function openChat() {
  const state = { draft: "", events: [], pending: [], resolved: new Set() };
  let stream;
  vm.runInNewContext(code, {
    source: null, active: { id: "codex", kind: "session" }, states: new Map([["codex", state]]),
    document: { hidden: false }, renderFooter() {}, renderSessions() {}, renderEvents() {},
    setTimeout: () => 1, clearTimeout() {},
    EventSource: class {
      constructor() { this.listeners = {}; stream = this; }
      close() {}
      addEventListener(name, fn) { this.listeners[name] = fn; }
    },
  });
  const say = events => stream.listeners.snapshot({ data: JSON.stringify(
    { status: "Connected", send: true, generation: "same", earlier: "c", events }) });
  return { state, say };
}

const now = Math.floor(Date.now() / 1000);
const recent = now - 3600;
const old = now - 8 * 86400;
const notice = { id: "history-size-limit", kind: "notice", role: "system", text: "Older turns trimmed (size limit)" };

// The rows that "Load earlier" brought, the rows of the snapshot before and after the change, and the older rows then.
for (const [name, loaded, before, after, expected] of [
  ["a loaded row without a time stays", [{ id: "a" }], [{ id: "b" }], [{ id: "b" }, { id: "c" }], ["a"]],
  ["a live row without a time stays when it leaves the snapshot",
    [{ id: "a", timestamp: recent }], [{ id: "b" }, { id: "c" }], [{ id: "c" }, { id: "d" }], ["a", "b"]],
  ["a row of more than seven days goes, a recent one stays",
    [{ id: "a", timestamp: old }, { id: "b", timestamp: recent }], [{ id: "c" }], [{ id: "c" }, { id: "d" }], ["b"]],
  ["a row that the snapshot holds is there once", [{ id: "a" }], [{ id: "b" }], [{ id: "a" }, { id: "b" }], []],
  ["the size notice goes with its snapshot", [{ id: "a" }], [notice, { id: "b" }], [{ id: "b" }, { id: "c" }], ["a"]],
]) {
  const { state, say } = openChat();
  say(before);
  state.older = loaded;
  say(after);
  assert.deepEqual(Array.from(state.older, item => item.id), expected, name);
  assert.deepEqual(Array.from(state.events, item => item.id), after.map(item => item.id), name);
}
console.log("Older messages stay after new events, with and without a time.");
console.log("OK");
