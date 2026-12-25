// A reload keeps the selected session: the id rides in the address as #s=<id>. With no known id the only session opens, and
// of several the person chooses.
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
  showChoice: () => selected.push("choice"),
  URLSearchParams,
};
vm.createContext(env);
vm.runInContext("var sessions = globalThis.sessions;\n"
  + declarations(["hashSessionId", "rememberSession", "startSessionId", "onHistoryChange"]), env);

const both = env.sessions;
const only = [both[0]];
for (const hash of ["", "#s=gone"]) {
  env.location.hash = hash;
  assert.equal(env.startSessionId(), null, `"${hash}" with two sessions: the person chooses`);
  env.sessions = only;
  assert.equal(env.startSessionId(), "a", `"${hash}" with one session starts on it`);
  env.sessions = both;
}
env.location.hash = "";
env.rememberSession("a");
assert.deepEqual(replaced, ["#s=a"], "the first visit replaces the empty address, adding no history entry");
env.rememberSession("b c");
assert.deepEqual(pushed, ["#s=b%20c"], "selecting another session adds one history entry");
assert.equal(env.startSessionId(), "b c", "a reload on that address keeps the second session");
env.rememberSession("b c");
assert.equal(pushed.length, 1, "selecting the same session adds no history entry");
env.location.hash = "";
env.onHistoryChange();
assert.deepEqual(selected, ["choice"], "back to an address with no session shows the choice again");
env.location.hash = "#s=b%20c";
env.onHistoryChange();
assert.deepEqual(selected, ["choice", "b c"], "back to an address with a session shows that session");
env.sessions = only;
env.location.hash = "";
env.onHistoryChange();
assert.deepEqual(selected, ["choice", "b c", "a"], "back to an address with no session shows the only session");
env.sessions = both;
env.location.hash = "#s=gone";
env.rememberSession("a");
assert.equal(replaced.length, 2, "a stale id is replaced, not pushed");
// From the choice, the address without a session stays behind the chat, so that Back finds it. A stale id does not.
env.location.hash = "";
env.rememberSession("a", true);
assert.deepEqual([pushed.at(-1), pushed.length], ["#s=a", 2]);
env.location.hash = "#s=gone";
env.rememberSession("a", true);
assert.deepEqual([pushed.length, replaced.length], [2, 3]);
console.log("session reload: ok");
