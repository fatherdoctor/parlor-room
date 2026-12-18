const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const { declarations } = require("./web_source.js");
const markup = fs.readFileSync(path.join(__dirname, "../parlor_room/web/index.html"), "utf8");
assert.match(markup, /<button type="button" id="send-now"[^>]*>Send now<\/button>/);

async function test() {
  const state = {
    draft: "Draft", draftGeneration: "session", generation: "session", connection: "connected",
    canSend: true, controlPending: false, events: [], controls: { active: true, steer: "turn" },
  };
  const active = { id: "codex", label: "Codex", send: true, queuedInput: true };
  const attempts = [];
  let reject;
  const sendButton = {
    attrs: {}, dataset: {},
    setAttribute(name, value) { this.attrs[name] = String(value); },
    removeAttribute(name) { delete this.attrs[name]; },
    getAttribute(name) { return this.attrs[name] ?? null; },
  };
  const env = {
    active, states: new Map([[active.id, state]]),
    message: { value: "Draft", focus() {} }, sendNowButton: {}, sendButton,
    renderFooter() { env.syncComposer(); },
    reconcileSubmission() {},
    async request(url, body) {
      attempts.push([url, JSON.parse(JSON.stringify(body))]);
      if (reject) throw { status: 409 };
    },
  };
  vm.createContext(env);
  vm.runInContext(declarations(["sessionStatus", "STALE_DRAFT", "STALE_DRAFT_KEPT", "sendBlockReason",
    "logBlockReason", "syncComposer", "keepStaleDraft", "sendMessage"]), env);

  Object.assign(state, { canSend: false, lastGeneration: "session", delivery: "pending",
    status: "Terminal status is slow.", submission: { preview: "Previous message" } });
  env.syncComposer();
  assert.equal(env.sessionStatus(state, active.label)[1], state.status);
  assert.equal(env.message.disabled, false);
  assert.equal(env.message.value, "Draft");
  assert.equal(env.sendButton.getAttribute("aria-disabled"), "true");
  assert.equal(env.sendNowButton.disabled, true);
  Object.assign(state, { canSend: true, delivery: null, submission: undefined, status: "Connected" });
  env.syncComposer();
  assert.equal(env.sendNowButton.hidden, false);
  assert.equal(env.sendNowButton.disabled, false);
  reject = true;
  await env.sendMessage(true);
  assert.deepEqual(attempts[0], ["/api/control", {
    session: "codex", action: "steer", text: "Draft", token: "turn", generation: "session",
  }]);
  assert.equal(env.message.value, "Draft");
  assert.equal(state.feedback.error, true);
  reject = false;
  await env.sendMessage(true);
  assert.equal(env.message.value, "");
  assert.equal(state.submission, undefined);
  assert.equal(state.feedback.text, "Message sent to the current turn.");

  env.message.value = state.draft = "Queue me";
  state.draftGeneration = state.generation;
  state.controls = { active: false };
  env.syncComposer();
  assert.equal(env.sendNowButton.hidden, true);
  await env.sendMessage();
  assert.deepEqual(attempts[2], ["/api/send", { session: "codex", text: "Queue me", generation: "session" }]);
}

test().catch(error => { console.error(error); process.exitCode = 1; });
