// Disabled send button carries its exact reason on the button, a click never does nothing,
// and the terminal permission-prompt banner shows only when a permission prompt is open.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const { css, declarations } = require("./web_source.js");
const html = fs.readFileSync(path.join(__dirname, "../parlor_room/web/index.html"), "utf8");

function makeButton() {
  return {
    attrs: {}, dataset: {},
    setAttribute(name, value) { this.attrs[name] = String(value); },
    removeAttribute(name) { delete this.attrs[name]; },
    getAttribute(name) { return this.attrs[name] ?? null; },
  };
}

function makeHarness(sessionOverrides = {}, stateOverrides = {}, draft = "Hello") {
  const active = sessionOverrides === null ? null : {
    id: "gemini", label: "Gemini", send: true, approvals: false,
    ...sessionOverrides,
  };
  const state = {
    events: [], pending: [], draft, connection: "connected", status: "Connected",
    sending: false, canSend: true, feedback: null, generation: "gen-1",
    lastGeneration: "gen-1", draftGeneration: "gen-1", delivery: null,
    controls: null, recoveredDrafts: [],
    ...stateOverrides,
  };
  const notice = {
    textContent: "", hidden: true, classes: new Set(),
    classList: {
      toggle(name, on) { if (on) notice.classes.add(name); else notice.classes.delete(name); },
    },
  };
  const message = {
    value: draft, disabled: false, focused: false, placeholder: "",
    focus() { if (!this.disabled) this.focused = true; },
  };
  const sendButton = makeButton();
  const requests = [];
  const env = {
    active,
    states: active ? new Map([[active.id, state]]) : new Map(),
    message, notice, sendButton,
    activityStatus: { textContent: "", hidden: true },
    events: { dataset: {} },
    element: () => ({}),
    showDraftRecovery() {},
    renderSessionStatus() {},
    renderApprovals() {},
    renderTurnControls() {},
    renderContextChips() {},
    async request(url, body) { requests.push([url, body]); },
    // Stands in for ComposerBox, which tests/test_composer_phone_width.js checks in a browser: it puts what the box
    // would show on the plain objects above.
    drawBox({ text, disabled, placeholder, reason, voice }) {
      const empty = !text.trim();
      Object.assign(message, { disabled, placeholder });
      Object.assign(sendButton, { hidden: empty, disabled: false, title: reason || "Send" });
      sendButton.setAttribute("aria-label", "Send");
      if (reason) {
        sendButton.setAttribute("aria-disabled", "true");
        sendButton.dataset.reason = reason;
      } else {
        sendButton.removeAttribute("aria-disabled");
        delete sendButton.dataset.reason;
      }
      Object.assign(env.element("voice"), { hidden: !empty || !voice, disabled: Boolean(voice?.disabled) });
    },
  };
  vm.createContext(env);
  vm.runInContext(
    declarations([
      "STALE_DRAFT", "STALE_DRAFT_KEPT", "setNotice", "sendBlockReason", "hasPermissionPrompt",
      "logBlockReason", "visibleBlockReason", "syncComposer", "renderActivity", "renderFooter", "keepStaleDraft",
      "sendMessage",
    ]),
    env,
  );
  return { env, active, state, message, notice, sendButton, requests };
}

async function test() {
  // 1. Markup and CSS keep #send clickable (aria-disabled, no native disabled attribute).
  const sendTag = html.match(/<button[^>]*id="send"[^>]*>/)[0];
  assert.doesNotMatch(sendTag, /\sdisabled(?:\s|=|>)/, "#send must not use native disabled");
  assert.match(sendTag, /aria-disabled="true"/);
  assert.match(css(), /\.send-button\[aria-disabled="true"\]/);

  // 2. Every send=false reason shows on the button itself and clicking never does nothing.
  const sendFalseCases = [
    ["terminal_attached", { status: "Terminal attached. Send from there or detach it." },
      "Terminal attached. Send from there or detach it."],
    ["off", { status: "Browser input is off." },
      "Browser input is off."],
    ["draft", { status: "The terminal has a draft." },
      "The terminal has a draft."],
    ["dialog", { status: "Respond to the dialog in the terminal." },
      "Respond to the dialog in the terminal."],
    ["unknown", { status: "Terminal state is unknown. Send from the terminal. The reviewed Gemini screen could not be verified." },
      "Terminal state is unknown. Send from the terminal. The reviewed Gemini screen could not be verified."],
    ["unavailable", { status: "Terminal unavailable." },
      "Terminal unavailable."],
    ["slow", { status: "Terminal status is slow." },
      "Terminal status is slow."],
    ["receipt_pending", { delivery: "pending", status: "Connected" },
      "Sent. Receipt pending."],
    ["codex_unavailable", { status: "Codex unavailable" },
      "Codex unavailable"],
    ["view_only", { status: "View only. Send from the terminal." },
      "View only. Send from the terminal."],
    ["no_last_generation", { status: "", lastGeneration: null },
      "Send from the terminal."],
  ];

  for (const [name, overrides, expected] of sendFalseCases) {
    const h = makeHarness({}, { canSend: false, ...overrides }, "Check status");
    h.env.renderFooter();
    assert.equal(h.sendButton.disabled, false, `${name}: button stays clickable`);
    assert.equal(h.sendButton.getAttribute("aria-disabled"), "true", `${name}: aria-disabled`);
    assert.equal(h.sendButton.title, expected, `${name}: title`);
    assert.equal(h.sendButton.getAttribute("aria-label"), "Send", `${name}: aria-label`);
    assert.equal(h.sendButton.dataset.reason, expected, `${name}: data-reason`);

    // Clicking the disabled button shows the exact reason and does not POST /api/send.
    await h.env.sendMessage();
    assert.equal(h.requests.length, 0, `${name}: no /api/send`);
    assert.equal(h.notice.hidden, false, `${name}: notice visible on click`);
    assert.equal(h.notice.textContent, expected, `${name}: notice text on click`);
  }

  // 3. Other disabled reasons (read-only, connection states, stale draft, empty draft, sending, no session).
  const otherCases = [
    ["read_only", { send: false }, { status: "View only. Send from the terminal." }, "Hi",
      "View only. Send from the terminal."],
    ["connecting", {}, { connection: "connecting" }, "Hi", "Connecting…"],
    ["stalled", {}, { connection: "stalled" }, "Hi", "No recent updates. Waiting for connection…"],
    ["disconnected", {}, { connection: "disconnected" }, "Hi", "Connection lost. Reconnecting…"],
    ["empty_draft", {}, {}, "", "Type a message to send."],
    ["empty_busy_draft", {}, { controls: { active: true } }, "", "Type a message to send."],
    ["sending", {}, { sending: "send" }, "Hi", "Sending…"],
    ["no_session", null, {}, "Hi", "Select a session."],
  ];

  for (const [name, sessionOverrides, stateOverrides, draft, expected] of otherCases) {
    const h = makeHarness(sessionOverrides, stateOverrides, draft);
    h.env.syncComposer();
    assert.equal(h.sendButton.disabled, false, `${name}: button stays clickable`);
    assert.equal(h.sendButton.getAttribute("aria-disabled"), "true", `${name}: aria-disabled`);
    assert.equal(h.sendButton.title, expected, `${name}: title`);
    assert.equal(h.sendButton.getAttribute("aria-label"), "Send", `${name}: aria-label`);

    await h.env.sendMessage();
    assert.equal(h.requests.length, 0, `${name}: no /api/send`);
    assert.equal(h.notice.hidden, false, `${name}: click shows notice`);
    assert.equal(h.notice.textContent, expected, `${name}: click notice text`);
    if (name === "empty_draft") {
      assert.equal(h.message.focused, true, "empty draft click focuses the message field");
    }
  }

  // 4. Stale blocked-click feedback clears once the session becomes ready to send.
  const recovering = makeHarness({}, { canSend: false, status: "Terminal status is slow." }, "Retry me");
  recovering.env.renderFooter();
  await recovering.env.sendMessage();
  assert.equal(recovering.notice.textContent, "Terminal status is slow.");
  recovering.state.canSend = true;
  recovering.state.status = "Connected";
  recovering.env.renderFooter();
  assert.equal(recovering.notice.hidden, true);
  assert.equal(recovering.sendButton.getAttribute("aria-disabled"), null);
  assert.equal(recovering.sendButton.title, "Send");
  assert.equal(recovering.sendButton.dataset.reason, undefined);

  // 4b. A draft from before the session changed: the reason shows as text on the page, one press of Send keeps the
  // draft for the conversation shown now, and the next press sends it. No page reload.
  const stale = makeHarness({}, { draftGeneration: "old-gen", generation: "gen-2" }, "Hi");
  stale.env.renderFooter();
  const staleReason = "The session changed after you typed this. Check the conversation, then press Send to keep the draft.";
  assert.equal(stale.sendButton.getAttribute("aria-disabled"), "true");
  assert.equal(stale.sendButton.title, staleReason);
  assert.equal(stale.env.activityStatus.hidden, false, "stale draft: the reason is visible text");
  assert.equal(stale.env.activityStatus.textContent, staleReason);
  await stale.env.sendMessage();
  assert.equal(stale.requests.length, 0, "the first press only keeps the draft");
  assert.equal(stale.state.draftGeneration, "gen-2");
  assert.equal(stale.notice.textContent, "Draft kept for the conversation shown now. Press Send again to send it.");
  assert.equal(stale.sendButton.getAttribute("aria-disabled"), null);
  assert.equal(stale.env.activityStatus.hidden, true);
  await stale.env.sendMessage();
  assert.equal(JSON.stringify(stale.requests), JSON.stringify([["/api/send", { session: "gemini", text: "Hi", generation: "gen-2" }]]));

  // A stale draft with no live conversation to keep it for stays blocked, with its reason.
  const noView = makeHarness({}, { draftGeneration: "old-gen", generation: null, canSend: false }, "Hi");
  await noView.env.sendMessage();
  assert.equal(noView.requests.length, 0);
  assert.equal(noView.state.draftGeneration, "old-gen");
  assert.equal(noView.notice.textContent, staleReason);

  // 4c. Every reason that stops a typed draft is visible text, not only a title a phone never shows.
  const visibleCases = [
    [{ canSend: false, status: "Terminal state is unknown. Send from the terminal." },
      "Terminal state is unknown. Send from the terminal."],
    [{ connection: "stalled" }, "No recent updates. Waiting for connection…"],
    [{ connection: "connecting" }, "Connecting…"],
  ];
  for (const [overrides, expected] of visibleCases) {
    const h = makeHarness({}, overrides, "Typed text");
    h.env.renderFooter();
    assert.equal(h.env.activityStatus.hidden, false, `${expected}: visible`);
    assert.equal(h.env.activityStatus.textContent, expected);
  }
  // An empty field and a sendable draft show no reason line.
  for (const [overrides, draft] of [[{}, ""], [{}, "Ready to go"]]) {
    const h = makeHarness({}, overrides, draft);
    h.env.renderFooter();
    assert.equal(h.env.activityStatus.hidden, true);
  }

  // 5. Permission-prompt banner shows ONLY when a permission prompt is actually open.
  for (const status of [
    "Connected",
    "Terminal state is unknown. Send from the terminal.",
    "Terminal attached. Send from there or detach it.",
    "Browser input is off.",
    "The terminal has a draft.",
  ]) {
    const h = makeHarness({ approvals: false }, { canSend: status === "Connected", status }, "Hi");
    h.env.renderFooter();
    assert.equal(h.notice.hidden, true, `no permission banner for status: ${status}`);
    assert.equal(h.notice.textContent, "", `empty notice for status: ${status}`);
  }

  const dialogOpen = makeHarness(
    { approvals: false },
    { canSend: false, status: "Respond to the dialog in the terminal." },
    "Hi",
  );
  dialogOpen.env.renderFooter();
  assert.equal(dialogOpen.notice.hidden, false);
  assert.equal(dialogOpen.notice.textContent, "Answer permission prompts in the terminal.");

  // A question that is open in the terminal is named, and a message still sends.
  const question = makeHarness({}, { status: "A question is open in the terminal." }, "Hi");
  question.env.renderFooter();
  assert.equal(question.notice.textContent, "Answer permission prompts in the terminal.");
  assert.equal(question.sendButton.getAttribute("aria-disabled"), null);
  await question.env.sendMessage();
  assert.equal(question.requests.length, 1);
  question.state.delivery = "confirmed";
  question.env.renderFooter();
  assert.equal(question.notice.textContent, "Delivered. A question is open in the terminal.");
  question.state.status = "Connected";
  question.env.renderFooter();
  assert.equal(question.notice.textContent, "Delivered.");

  // A send to an agent that has ended: the text is in the field again, with the reason under the conversation.
  const ended = makeHarness({}, {}, "Keep me");
  ended.env.request = async () => {
    throw Object.assign(new Error("The agent has ended. Your message stays here."), { status: 422 });
  };
  await ended.env.sendMessage();
  assert.equal(ended.message.value, "Keep me");
  assert.equal(ended.state.draft, "Keep me");
  assert.equal(ended.notice.textContent, "The agent has ended. Your message stays here.");

  const pendingWithoutWebApprovals = makeHarness(
    { approvals: false },
    { canSend: true, status: "Connected", pending: [{ id: "1", summary: "Run command" }] },
    "Hi",
  );
  pendingWithoutWebApprovals.env.renderFooter();
  assert.equal(pendingWithoutWebApprovals.notice.hidden, false);
  assert.equal(pendingWithoutWebApprovals.notice.textContent, "Answer permission prompts in the terminal.");

  const pendingWithWebApprovals = makeHarness(
    { approvals: true },
    { canSend: true, status: "Connected", pending: [{ id: "1", summary: "Run command" }] },
    "Hi",
  );
  pendingWithWebApprovals.env.renderFooter();
  assert.equal(pendingWithWebApprovals.notice.hidden, true);
}

test().then(() => console.log("Send button carries every disabled reason, clicks never fail silently, and permission banner shows only for open prompts."))
  .catch(error => { console.error(error); process.exitCode = 1; });

// Exercise the same edit handler for native edits and local dictation.
function testInputModes() {
  const { env, state, message, sendButton, requests } = makeHarness({}, {}, "");
  const buttons = {};
  env.element = id => buttons[id] ??= {};
  message.dispatchEvent = event => {
    assert.equal(event.type, "input");
    env.editDraft();
  };
  env.Event = Event;
  env.window = { SpeechRecognition: class {
    processLocally = false;
    start() { assert.equal(this.processLocally, true); }
    abort() { this.aborted = true; }
  } };
  vm.runInContext(declarations(["toggleVoice", "editDraft"]), env);
  env.syncComposer();
  assert.equal(buttons.voice.hidden, false);
  assert.equal(sendButton.hidden, true);
  env.toggleVoice();
  const first = state.recognition;
  message.value = "Pasted text";
  env.editDraft();
  assert.equal(first.aborted, true);
  const result = { resultIndex: 0, results: [[{ transcript: "Dictated text" }]] };
  first.onresult(result);
  assert.equal(state.draft, "Pasted text");
  assert.equal(buttons.voice.hidden, true);
  assert.equal(sendButton.hidden, false);
  message.value = "";
  env.editDraft();
  env.toggleVoice();
  state.recognition.onresult(result);
  assert.equal(state.draft, "Dictated text");
  assert.equal(state.draftGeneration, state.generation);
  assert.equal(sendButton.title, "Send");
  state.controls = { active: true };
  env.syncComposer();
  assert.equal(sendButton.title, "Send");
  assert.equal(requests.length, 0);
}
testInputModes();
