const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const { declarations, moduleScript } = require("./web_source.js");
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
    renderFooter() { env.syncComposer(); },
    crypto, renderEvents() {}, conversationHistory: {}, setTimeout: () => 0, clearTimeout() {},
    async request(url, body) {
      attempts.push([url, JSON.parse(JSON.stringify(body))]);
    },
  };
  vm.createContext(env);
  vm.runInContext(moduleScript("messages/ui-outbox.js") + declarations(["sessionStatus", "STALE_DRAFT", "STALE_DRAFT_KEPT", "sendBlockReason",
    "logBlockReason", "syncComposer", "keepStaleDraft", "answered", "SEND_ANSWER_MS", "sendMessage", "showOwnMessage", "mayTakeNext", "emptyOutbox", "put"]), env);

  for (const busy of [true, false]) {
    state.controls = { active: busy, steer: "turn", queued: ["Old"] };
    env.message.value = state.draft = "Draft";
    state.draftGeneration = state.generation;
    env.syncComposer();
    assert.equal(sendButton.title, "Send");
    assert.equal(sendButton.getAttribute("aria-label"), "Send");
    assert.equal(env.message.placeholder, "Message Codex");
    env.sendMessage();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(attempts.at(-1), ["/api/send", {
      session: "codex", text: "Draft", generation: "session", id: attempts.at(-1)[1].id,
    }]);
    assert.match(attempts.at(-1)[1].id, /^[a-f0-9]{32}$/);
    assert.equal(env.message.value, "");
  }
  assert.equal(attempts.length, 2);
}

test().catch(error => { console.error(error); process.exitCode = 1; });
