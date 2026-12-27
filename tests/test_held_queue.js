const assert = require("node:assert/strict");
const vm = require("node:vm");

const { appSource, declarations } = require("./web_source.js");

const file = appSource();
const canSendLine = file.split("\n").find(line => line.trim().startsWith("state.canSend = "));
assert.ok(canSendLine, "the snapshot handler sets canSend");
const state = { generation: "current", connection: "connected", controls: { stop: "turn" } };
const calls = [];
const env = {
  active: { id: "demo" }, states: new Map([["demo", state]]), state,
  request: async (url, body) => calls.push([url, body]), renderFooter() {},
};
vm.createContext(env);
vm.runInContext(declarations(["stopTurn"]), env);
for (const send of [false, true]) {
  env.snapshot = { send, hold: true };
  vm.runInContext(canSendLine, env);
  assert.equal(state.canSend, send);
}
env.stopTurn().then(() => {
  assert.deepEqual(JSON.parse(JSON.stringify(calls)), [["/api/control", {
    session: "demo", action: "stop", generation: "current", token: "turn",
  }]]);
  assert.equal(state.controlPending, false);
});
