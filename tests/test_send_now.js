const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const { declarations } = require("./web_source.js");
const markup = fs.readFileSync(path.join(__dirname, "../parlor_room/web/index.html"), "utf8");
assert.doesNotMatch(markup, /send-now|queue-editor|run-queue|queue-items/);

async function test() {
  const state = {
    draft: "Draft", draftGeneration: "session", generation: "session", connection: "connected",
    canSend: true, controlPending: false, events: [], controls: { active: true, steer: "turn" },
  };
  const active = { id: "codex", label: "Codex", send: true, queuedInput: true };
  const attempts = [];
  const sendButton = {
    attrs: {}, dataset: {},
    setAttribute(name, value) { this.attrs[name] = String(value); },
    removeAttribute(name) { delete this.attrs[name]; },
    getAttribute(name) { return this.attrs[name] ?? null; },
  };
  const env = {
    active, states: new Map([[active.id, state]]),
    message: { value: "Draft", focus() {} }, sendButton,
    // Stands in for ComposerBox, which tests/test_composer_phone_width.js checks in a browser.
    drawBox({ placeholder, reason }) {
      env.message.placeholder = placeholder;
      sendButton.title = reason || "Send";
      sendButton.setAttribute("aria-label", "Send");
    },
    // The line that the page shows now.
    setNotice(text, error = false) { env.line = { text, error }; },
    events: { dataset: {} }, element: () => ({}),
    showDraftRecovery() {}, renderSessionStatus() {}, renderApprovals() {}, renderTurnControls() {},
    renderContextChips() {}, renderActivity() {},
    answer: { ok: true },
    async request(url, body) {
      attempts.push([url, JSON.parse(JSON.stringify(body))]);
      return env.answer;
    },
  };
  vm.createContext(env);
  vm.runInContext(declarations(["sessionStatus", "STALE_DRAFT", "STALE_DRAFT_KEPT", "sendBlockReason",
    "logBlockReason", "syncComposer", "keepStaleDraft", "sendMessage", "renderFooter", "hasPermissionPrompt",
    "editDraft", "isUserTranscriptEntry", "sentBaseline", "reconcileSentMessages", "recordSentMessage"]), env);

  for (const busy of [true, false]) {
    state.controls = { active: busy, steer: "turn", queued: ["Old"] };
    env.message.value = state.draft = "Draft";
    state.draftGeneration = state.generation;
    env.syncComposer();
    assert.equal(sendButton.title, "Send");
    assert.equal(sendButton.getAttribute("aria-label"), "Send");
    assert.equal(env.message.placeholder, "Message Codex");
    await env.sendMessage();
    assert.deepEqual(attempts.at(-1), ["/api/send", {
      session: "codex", text: "Draft", generation: "session",
    }]);
    assert.equal(env.message.value, "");
    assert.equal(env.line.text, "", "a message that a turn reads needs no line");
  }
  assert.equal(attempts.length, 2);

  // A message that waits has a quiet line until it shows in the conversation or the next one is sent.
  const type = text => { env.message.value = text; env.editDraft(); };
  const send = async (text, answer) => {
    type(text);
    env.answer = answer;
    await env.sendMessage();
  };
  const waits = { ok: true, queued: true };
  const shown = text => {
    state.events = [...state.events, { id: `row-${state.events.length}`, role: "user", kind: "message", text }];
    env.reconcileSentMessages(state);
    env.renderFooter();
  };
  await send("First", waits);
  assert.match(env.line.text, /^Queued/);
  assert.equal(env.line.error, false);
  type("Next");
  assert.match(env.line.text, /^Queued/, "typing does not take the line away");
  shown("Another message");
  assert.match(env.line.text, /^Queued/);
  shown("First");
  assert.equal(env.line.text, "");

  await send("Second", waits);
  assert.match(env.line.text, /^Queued/);
  await send("Third", { ok: true });
  assert.equal(env.line.text, "");

  // The message can be in the conversation before the answer of its send.
  env.request = async () => { shown("Fourth"); return waits; };
  await send("Fourth", waits);
  assert.equal(env.line.text, "");
}

test().catch(error => { console.error(error); process.exitCode = 1; });
