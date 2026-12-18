const assert = require("node:assert/strict");
const vm = require("node:vm");

const { declarations } = require("./web_source.js");
const code = declarations(["accessRequired", "closeStream", "STALE_DRAFT", "STALE_DRAFT_KEPT", "sendBlockReason",
  "logBlockReason", "syncComposer", "showDraftRecovery", "keepStaleDraft", "sendMessage"]);

function openComposer() {
  const active = { id: "codex", label: "Codex", send: true, queuedInput: true };
  const state = {
    draft: "First", draftGeneration: "session", generation: "session", connection: "connected",
    canSend: true, sending: false, events: [], recoveredDrafts: [],
  };
  const message = {
    value: state.draft, focused: false,
    set disabled(value) { this.locked = value; if (value) this.focused = false; },
    get disabled() { return this.locked; },
    focus() { if (!this.disabled) this.focused = true; },
  };
  const requests = [];
  const recovery = {};
  const list = { replaceChildren(...items) { this.items = items; } };
  const elements = { "draft-recovery": recovery, "recovered-drafts": list,
    "session-title": {}, "session-status": {} };
  const sendButton = {
    attrs: {}, dataset: {},
    setAttribute(name, value) { this.attrs[name] = String(value); },
    removeAttribute(name) { delete this.attrs[name]; },
    getAttribute(name) { return this.attrs[name] ?? null; },
  };
  const env = {
    active, states: new Map([[active.id, state]]), message, sendButton, sendNowButton: {},
    source: null, sessions: [active], drawer: { close() {} },
    queueEditor: { close() {} }, stopButton: {},
    approvals: { replaceChildren() {} }, events: { replaceChildren() {} },
    turnControls: {}, activityStatus: {}, setNotice() {}, setSessionStatus() {}, renderSessions() {},
    renderContextChips() {},
    element: id => elements[id],
    textElement: (tag, text) => ({ tag, text }),
    renderFooter() { env.syncComposer(); env.showDraftRecovery(state); },
    reconcileSubmission() {},
    request(url, data) {
      return new Promise((resolve, reject) => requests.push({ url, data, resolve, reject }));
    },
  };
  vm.runInNewContext("let displayedRecovery;\n" + code, env);
  env.renderFooter();
  function typeNext() {
    assert.equal(message.disabled, false);
    assert.equal(message.focused, true);
    message.value = state.draft = "Second";
    state.draftGeneration = "session";
  }
  return { env, state, message, requests, list, recovery, typeNext };
}

async function test() {
  const disconnected = openComposer();
  disconnected.message.focus();
  disconnected.state.connection = "stalled";
  disconnected.env.renderFooter();
  assert.equal(disconnected.message.disabled, false);
  assert.equal(disconnected.message.focused, true);
  assert.equal(disconnected.env.sendButton.getAttribute("aria-disabled"), "true");
  disconnected.state.lastGeneration = "session";
  disconnected.state.generation = null;
  disconnected.state.canSend = false;
  disconnected.env.renderFooter();
  assert.equal(disconnected.message.focused, true);
  assert.equal(disconnected.message.value, "First");
  disconnected.state.connection = "connected";
  disconnected.state.generation = "different";
  disconnected.state.canSend = true;
  disconnected.env.renderFooter();
  assert.equal(disconnected.env.sendButton.getAttribute("aria-disabled"), "true");

  const working = openComposer();
  working.env.renderFooter();
  assert.equal(working.message.placeholder, "Message Codex");
  working.state.controls = { active: true };
  working.message.value = "";
  working.env.renderFooter();
  assert.equal(working.message.placeholder, "Queue a message");

  const page = openComposer();
  const sending = page.env.sendMessage();
  assert.equal(page.message.value, "");
  assert.equal(page.env.sendButton.getAttribute("aria-disabled"), "true");
  assert.equal(page.requests[0].data.text, "First");
  page.typeNext();
  await page.env.sendMessage();
  assert.equal(page.requests.length, 1);
  page.requests[0].resolve();
  await sending;
  assert.equal(page.message.value, "Second");
  assert.equal(page.message.focused, true);
  assert.equal(page.env.sendButton.getAttribute("aria-disabled"), null);

  const recoveryPage = openComposer();
  const failed = recoveryPage.env.sendMessage();
  recoveryPage.typeNext();
  recoveryPage.requests[0].reject({ status: 503 });
  await failed;
  assert.equal(recoveryPage.message.value, "Second");
  assert.equal(recoveryPage.recovery.hidden, false);
  assert.equal(recoveryPage.list.items[0].text, "First");

  const emptyPage = openComposer();
  const failedWithNoNextDraft = emptyPage.env.sendMessage();
  emptyPage.requests[0].reject({ status: 503 });
  await failedWithNoNextDraft;
  assert.equal(emptyPage.message.value, "First");
  assert.equal(emptyPage.message.focused, true);
  assert.equal(emptyPage.recovery.hidden, true);

  const expiredPage = openComposer();
  const expired = expiredPage.env.sendMessage();
  expiredPage.typeNext();
  expiredPage.requests[0].reject({ status: 401 });
  await expired;
  assert.equal(expiredPage.env.states.size, 0);
  assert.equal(expiredPage.message.disabled, true);
  assert.equal(expiredPage.recovery.hidden, false);
  assert.equal(expiredPage.recovery.open, true);
  assert.deepEqual(expiredPage.list.items.map(item => item.text), ["First", "Second"]);

  const expiredOnlyPage = openComposer();
  const expiredOnly = expiredOnlyPage.env.sendMessage();
  expiredOnlyPage.requests[0].reject({ status: 401 });
  await expiredOnly;
  assert.equal(expiredOnlyPage.env.states.size, 0);
  assert.deepEqual(expiredOnlyPage.list.items.map(item => item.text), ["First"]);
}

test().then(() => console.log("Queue keeps focus and preserves new drafts when delivery succeeds or fails."))
  .catch(error => { console.error(error); process.exitCode = 1; });
