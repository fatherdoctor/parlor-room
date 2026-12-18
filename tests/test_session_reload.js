// A reload keeps the selected session: the id rides in the address as #s=<id>, and an unknown id falls back to the first.
const assert = require("node:assert/strict");
const vm = require("node:vm");

const { declarations } = require("./web_source.js");
const pushed = [];
const env = {
  sessions: [{ id: "a" }, { id: "b c" }],
  location: { hash: "" },
  window: { history: { pushState: (_state, _title, url) => { pushed.push(url); env.location.hash = url; } } },
  URLSearchParams,
};
vm.createContext(env);
vm.runInContext("var sessions = globalThis.sessions;\n"
  + declarations(["hashSessionId", "rememberSession", "startSessionId"]), env);

env.location.hash = "";
assert.equal(env.startSessionId(), "a", "no id in the address starts on the first session");
env.rememberSession("b c");
assert.deepEqual(pushed, ["#s=b%20c"], "selecting a session writes it to the address");
assert.equal(env.startSessionId(), "b c", "a reload on that address keeps the second session");
env.rememberSession("b c");
assert.equal(pushed.length, 1, "selecting the same session adds no history entry");
env.location.hash = "#s=gone";
assert.equal(env.startSessionId(), "a", "an unknown id falls back to the first session");
console.log("session reload: ok");
