// A reload keeps the selected session: the id rides in the address as #s=<id>, and an unknown id falls back to the first.
const assert = require("node:assert/strict");
const vm = require("node:vm");

const { declarations } = require("./web_source.js");
const pushed = [];
const replaced = [];
const selected = [];
const env = {
  sessions: [{ id: "a" }, { id: "b c" }],
  location: { hash: "" },
  window: { history: {
    pushState: (_state, _title, url) => { pushed.push(url); env.location.hash = url; },
    replaceState: (_state, _title, url) => { replaced.push(url); env.location.hash = url; },
  } },
  selectSession: id => selected.push(id),
  URLSearchParams,
};
vm.createContext(env);
vm.runInContext("var sessions = globalThis.sessions;\n"
  + declarations(["hashSessionId", "rememberSession", "startSessionId", "onHistoryChange"]), env);

env.location.hash = "";
assert.equal(env.startSessionId(), "a", "no id in the address starts on the first session");
env.rememberSession("a");
assert.deepEqual(replaced, ["#s=a"], "the first visit replaces the empty address, adding no history entry");
env.rememberSession("b c");
assert.deepEqual(pushed, ["#s=b%20c"], "selecting another session adds one history entry");
assert.equal(env.startSessionId(), "b c", "a reload on that address keeps the second session");
env.rememberSession("b c");
assert.equal(pushed.length, 1, "selecting the same session adds no history entry");
env.location.hash = "#s=gone";
assert.equal(env.startSessionId(), "a", "an unknown id falls back to the first session");
env.location.hash = "";
env.onHistoryChange();
assert.deepEqual(selected, ["a"], "back to an address with no session shows the first session");
env.location.hash = "#s=b%20c";
env.onHistoryChange();
assert.deepEqual(selected, ["a", "b c"], "back to an address with a session shows that session");
env.location.hash = "#s=gone";
env.rememberSession("a");
assert.equal(replaced.length, 2, "a stale id is replaced, not pushed");
console.log("session reload: ok");
