const assert = require("node:assert/strict");
const vm = require("node:vm");
const { declarations, moduleScript } = require("./web_source.js");
const env = {};
vm.createContext(env);
vm.runInContext(moduleScript("core/status-words.js") + declarations(["STALE_DRAFT", "sendBlockReason"]), env);
const session = { send: true };
const state = { connection: "connected", draftGeneration: "first", generation: null,
  canSend: false, status: "Terminal unavailable.", delivery: null };
assert.equal(env.sendBlockReason(session, state, "Draft"), state.status);
// Also while the last message waits for its confirmation: the draft stays in the box.
assert.equal(env.sendBlockReason(session, { ...state, delivery: "pending" }, "Draft"), state.status);
