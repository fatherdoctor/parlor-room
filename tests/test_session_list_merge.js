// The session list follows the server: a linked agent appears, a removed one goes, and kept sessions keep state.
const assert = require("node:assert/strict");
const vm = require("node:vm");

const { declarations } = require("./web_source.js");
const selected = [];
let closed = 0;
let status = null;
const env = {
  sessions: [{ id: "a", label: "Studio Planning", provider: "claude" }],
  states: new Map(),
  active: null,
  source: { close: () => { closed += 1; } },
  message: { value: "kept draft" },
  selectSession: id => { selected.push(id); env.active = env.sessions.find(session => session.id === id); },
  showNoSessions: () => { status = "first setup"; },
  showChoice: () => { status = "choice"; },
};
vm.createContext(env);
vm.runInContext("var sessions = globalThis.sessions, states = globalThis.states, active = globalThis.active, "
  + "source = globalThis.source;\n" + declarations(["newSessionState", "validSessions", "named", "mergeSessionList",
  "closeStream", "leftDrafts"]) + "\nglobalThis.read = () => ({ sessions, active, source });"
  + "\nglobalThis.setActive = id => { active = sessions.find(session => session.id === id); };", env);

env.states.set("a", Object.assign(env.newSessionState(), { draft: "kept draft" }));
const first = env.read().sessions[0];
env.setActive("a");

env.mergeSessionList([
  { id: "a", label: "Studio Planning", provider: "claude", summary: { status: "Working" } },
  { id: "claude-2", label: "Night desk", provider: "claude" },
  { id: 7, label: "bad" },
]);
let view = env.read();
assert.deepEqual(view.sessions.map(session => session.id), ["a", "claude-2"]);
assert.equal(view.sessions[0], first, "a kept session keeps its object");
assert.equal(view.sessions[0].summary.status, "Working");
assert.equal(env.states.get("a").draft, "kept draft");
assert.equal(env.states.get("claude-2").draft, "");
assert.deepEqual(selected, [], "the active session stays selected");

env.mergeSessionList([{ id: "claude-2", label: "Night desk", provider: "claude" }]);
view = env.read();
assert.equal(closed, 1, "the removed active session's stream closes");
assert.equal(env.states.has("a"), false);
assert.deepEqual([selected, status, view.active], [[], "choice", null], "the person chooses, also when one is left");

env.mergeSessionList([]);
assert.equal(status, "first setup", "an empty list shows the first-setup view");
assert.equal(env.states.size, 0);

// What a new list does to the page, one after the other: the chat that opens by itself, or what the page shows.
const rowsOf = ids => ids.map(id => ({ id, label: id }));
for (const [ids, opened, shown, why] of [
  [["a"], ["a"], null, "the first chat of an empty list opens"],
  [["a", "b", "c"], [], null, "a later one does not"],
  [["b", "c"], [], "choice", "the open one goes, and two are left"],
  [["b", "c", "d"], [], null, "who is choosing keeps the page"],
  [["d"], [], null, "also when one is left"],
  [[], [], "first setup", "none is left"],
  [["e", "f"], [], "choice", "two come at once"],
]) {
  selected.length = 0;
  status = null;
  env.mergeSessionList(rowsOf(ids));
  assert.deepEqual([selected, status], [opened, shown], why);
}

// A chat that comes back to the list has the text that was typed in it, and a new chat has none.
env.mergeSessionList(rowsOf(["a", "e", "f", "g"]));
assert.deepEqual(["a", "e", "f", "g"].map(id => env.states.get(id).draft), ["kept draft", "", "", ""]);
console.log("session list merge: ok");
