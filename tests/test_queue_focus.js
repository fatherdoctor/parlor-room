const assert = require("node:assert/strict");
const vm = require("node:vm");

const { declarations } = require("./web_source.js");
const code = declarations(["stopPlayback", "accessRequired", "closeStream", "STALE_DRAFT", "STALE_DRAFT_KEPT", "sendBlockReason",
  "logBlockReason", "syncComposer", "showDraftRecovery", "keepStaleDraft", "sendMessage"]);

// Stands in for ComposerBox, which tests/test_composer_phone_width.js checks in a browser: it puts what the box
// would show on the plain objects of `env`.
function fakeBox(env) {
  return ({ text, disabled, placeholder, reason, voice }) => {
    const empty = !text.trim();
    Object.assign(env.message, { disabled, placeholder });
    Object.assign(env.sendButton, { hidden: empty, title: reason || "Send" });
    if (reason) env.sendButton.setAttribute("aria-disabled", "true");
    else env.sendButton.removeAttribute("aria-disabled");
    Object.assign(env.element("voice"), { hidden: !empty || !voice, disabled: Boolean(voice?.disabled) });
  };
}

function openComposer() {
  const active = { id: "codex", label: "Codex", send: true };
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
    active, states: new Map([[active.id, state]]), message, sendButton,
    source: null, sessions: [active], drawer: { close() {} },
    stopButton: {},
    approvals: { replaceChildren() {} }, events: { replaceChildren() {} },
    turnControls: {}, activityStatus: {}, setNotice() {}, setSessionStatus() {}, renderSessions() {},
    renderContextChips() {},
    element: id => elements[id] ?? {},
    textElement: (tag, text) => ({ tag, text }),
    renderFooter() { env.syncComposer(); env.showDraftRecovery(state); },
    reconcileSubmission() {},
    request(url, data) {
      return new Promise((resolve, reject) => requests.push({ url, data, resolve, reject }));
    },
  };
  env.drawBox = fakeBox(env);
  vm.runInNewContext("let displayedRecovery; let playing = null;\n" + code, env);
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
  for (const touch of [false, true]) {
    for (const busy of [false, true]) {
      for (const success of [false, true]) {
        const { env, state, message, requests } = openComposer();
        const cleared = [];
        const buttons = { voice: {} };
        env.element = id => buttons[id] ?? {};
        env.navigator = { maxTouchPoints: touch ? 1 : 0 };
        env.document = { documentElement: { style: { removeProperty: name => cleared.push(name) } } };
        message.blur = () => { message.focused = false; };
        message.selectionStart = 1;
        message.selectionEnd = 4;
        message.setSelectionRange = (start, end) => { message.restored = [start, end]; };
        state.controls = { active: busy, stop: busy ? "stop" : null };
        env.syncComposer();
        assert.equal(buttons.voice.hidden, true);
        assert.equal(env.sendButton.title, "Send");
        const pending = env.sendMessage();
        assert.equal(message.focused, true);
        assert.equal(buttons.voice.disabled, true);
        assert.equal(requests[0].url, "/api/send");
        assert.equal(requests[0].data.text, "First");
        if (success) requests[0].resolve();
        else requests[0].reject({ status: 503 });
        await pending;
        assert.equal(message.focused, !(touch && success));
        assert.equal(message.value, success ? "" : "First");
        assert.equal(buttons.voice.hidden, !success);
        assert.deepEqual(cleared, touch && success ? ["--visible-top", "--visible-height"] : []);
        if (!success) assert.deepEqual(message.restored, [1, 4]);
      }
    }
  }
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
  assert.equal(working.message.placeholder, "Message Codex");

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

  await testSentCopies();
}

async function testSentCopies() {
  const sentCode = declarations([
    "isUserTranscriptEntry", "sentBaseline", "clearSentMessages", "reconcileSentMessages", "recordSentMessage",
    "renderEvents", "sameTranscriptEvent", "STALE_DRAFT", "STALE_DRAFT_KEPT", "sendBlockReason",
    "logBlockReason", "syncComposer", "keepStaleDraft", "sendMessage",
  ]);
  const primary = { id: "codex", label: "Codex", send: true };
  const other = { id: "claude", label: "Claude", send: true };
  const state = {
    draft: "Repeat", draftGeneration: "gen-1", generation: "gen-1", connection: "connected",
    canSend: true, sending: false, feedback: null, recoveredDrafts: [],
    controls: { active: true, stop: "stop-1" },
    events: [{ id: "u0", role: "user", kind: "message", text: "Repeat" }],
    sentMessages: [], matchedEventIds: new Set(), matchedUserIndices: new Set(),
  };
  const otherState = {
    draft: "", draftGeneration: null, generation: "other-1", connection: "connected",
    canSend: true, sending: false, feedback: null, recoveredDrafts: [],
    events: [], sentMessages: [], matchedEventIds: new Set(), matchedUserIndices: new Set(),
  };
  const message = {
    value: state.draft, focused: true,
    set disabled(value) { this.locked = value; if (value) this.focused = false; },
    get disabled() { return this.locked; },
    focus() { if (!this.disabled) this.focused = true; },
  };
  const sendButton = {
    attrs: {}, dataset: {},
    setAttribute(name, value) { this.attrs[name] = String(value); },
    removeAttribute(name) { delete this.attrs[name]; },
    getAttribute(name) { return this.attrs[name] ?? null; },
  };
  const events = {
    children: [], dataset: {},
    querySelectorAll() { return []; },
    querySelector() { return null; },
    append(...items) { this.children.push(...items); },
    replaceChildren(...items) { this.children = items; },
    prepend(item) { this.children.unshift(item); },
  };
  const conversationHistory = { scrollHeight: 400, scrollTop: 40, clientHeight: 100 };
  const requests = [];
  const env = {
    active: primary,
    states: new Map([[primary.id, state], [other.id, otherState]]),
    message, sendButton, events, conversationHistory, element: () => ({}),
    document: { activeElement: null },
    isToolStep: () => false,
    hasPeerResultChanges: () => false,
    eventRows: items => items.map(item => ({
      id: item.id, role: item.role, text: item.text, sent: Boolean(item.sent),
    })),
    textElement: (tag, text, className = "") => ({ tag, textContent: text, className }),
    renderFooter() { env.syncComposer(); },
    setNotice() {},
    request(url, data) {
      return new Promise((resolve, reject) => requests.push({ url, data, resolve, reject }));
    },
  };
  env.drawBox = fakeBox(env);
  vm.runInNewContext("let displayedActivity = null;\n" + sentCode, env);
  env.renderEvents(state);
  conversationHistory.scrollTop = 40;

  // 1. After Send succeeds, show the copy marked sent without matching earlier history,
  // while preserving newer typing, scroll position, focus, and Stop.
  const firstSend = env.sendMessage();
  assert.equal(events.children.length, 1, "no copy appears before Send succeeds");
  message.value = state.draft = "Next draft";
  state.draftGeneration = "gen-1";
  requests.shift().resolve();
  await firstSend;
  assert.deepEqual(events.children.map(row => [row.text, row.sent]), [["Repeat", false], ["Repeat", true]]);
  assert.equal(state.events.length, 1, "transcript stays intact");
  assert.equal(message.value, "Next draft");
  assert.equal(message.focused, true);
  assert.equal(conversationHistory.scrollTop, 40, "scrolled-up position is preserved");
  assert.equal(state.controls.stop, "stop-1");

  // 2. A second identical message stays distinct; near-bottom scroll advances to show it.
  conversationHistory.scrollTop = 350;
  message.value = state.draft = "Repeat";
  state.draftGeneration = "gen-1";
  const secondSend = env.sendMessage();
  requests.shift().resolve();
  await secondSend;
  assert.deepEqual(events.children.map(row => [row.text, row.sent]), [
    ["Repeat", false], ["Repeat", true], ["Repeat", true],
  ]);
  assert.equal(conversationHistory.scrollTop, 400);

  // 3. Earlier history (state.older) and peer entries never clear sent copies.
  state.older = [{ id: "old-1", role: "user", kind: "message", text: "Repeat" }];
  state.events = [...state.events, { id: "peer-1", role: "user", kind: "peer", text: "Repeat" }];
  assert.equal(env.reconcileSentMessages(state), false);
  assert.equal(state.sentMessages.length, 2);

  // 4. Identical copies clear one per new user transcript entry.
  state.older = undefined;
  state.events = [
    { id: "u0", role: "user", kind: "message", text: "Repeat" },
    { id: "u1", role: "user", kind: "message", text: "Repeat" },
  ];
  assert.equal(env.reconcileSentMessages(state), true);
  assert.equal(state.sentMessages.length, 1);
  assert.equal(env.reconcileSentMessages(state), false, "an already matched entry does not clear the second copy");
  state.events = [...state.events, { id: "u2", role: "user", kind: "message", text: "Repeat" }];
  assert.equal(env.reconcileSentMessages(state), true);
  assert.equal(state.sentMessages.length, 0);
  env.renderEvents(state);
  assert.equal(events.children.some(row => row.sent), false);

  // 5. Multiple copies clear together only on an exact newline-joined entry; do not split or guess.
  for (const text of ["First", "Second"]) {
    message.value = state.draft = text;
    state.draftGeneration = "gen-1";
    const pending = env.sendMessage();
    requests.shift().resolve();
    await pending;
  }
  assert.equal(state.sentMessages.length, 2);
  state.events = [
    ...state.events,
    { id: "bad-1", role: "user", kind: "message", text: "First\n\nSecond" },
    { id: "bad-2", role: "user", kind: "message", text: "First Second" },
    { id: "bad-3", role: "user", kind: "message", text: "First\nSecond\nThird" },
  ];
  assert.equal(env.reconcileSentMessages(state), false);
  assert.equal(state.sentMessages.length, 2);
  state.events = [...state.events, { id: "u3", role: "user", kind: "message", text: "First\nSecond" }];
  assert.equal(env.reconcileSentMessages(state), true);
  assert.equal(state.sentMessages.length, 0);
  assert.equal(state.events.at(-1).text, "First\nSecond", "joined transcript entry stays intact");

  // 6. Matching text that arrived before /api/send returned produces no duplicate (single and newline-joined).
  message.value = state.draft = "Race";
  state.draftGeneration = "gen-1";
  const raceSend = env.sendMessage();
  state.events = [...state.events, { id: "u4", role: "user", kind: "message", text: "Race" }];
  env.renderEvents(state);
  requests.shift().resolve();
  await raceSend;
  assert.equal(state.sentMessages.length, 0);
  assert.equal(events.children.filter(row => row.text === "Race").length, 1);

  message.value = state.draft = "Part 1";
  state.draftGeneration = "gen-1";
  const part1 = env.sendMessage();
  requests.shift().resolve();
  await part1;
  message.value = state.draft = "Part 2";
  state.draftGeneration = "gen-1";
  const part2 = env.sendMessage();
  state.events = [...state.events, { id: "u5", role: "user", kind: "message", text: "Part 1\nPart 2" }];
  assert.equal(env.reconcileSentMessages(state), false, "does not guess before the second send returns");
  requests.shift().resolve();
  await part2;
  assert.equal(state.sentMessages.length, 0);
  assert.equal(events.children.filter(row => row.sent).length, 0);

  // A row can leave the live window while the request is still in flight.
  message.value = state.draft = "Early";
  state.draftGeneration = "gen-1";
  const early = env.sendMessage();
  const live = { id: "early", role: "user", text: "Early" };
  state.events.push(live);
  env.reconcileSentMessages(state);
  state.older = [state.events.pop()];
  requests.shift().resolve();
  await early;
  assert.equal(state.sentMessages.length, 0, "the early live row still counts after it moves to history");

  message.value = state.draft = "Later  reply ";
  state.draftGeneration = "gen-1";
  const later = env.sendMessage();
  state.older.push({ id: "paged", role: "user", text: "Later  reply " });
  requests.shift().resolve();
  await later;
  assert.equal(state.sentMessages.length, 1, "paged history is not a receipt");
  state.events.push({ id: "later", role: "user", text: "Later reply" });
  assert.equal(env.reconcileSentMessages(state), true, "a refresh can match normalized spacing");
  assert.equal(state.sentMessages.length, 0);
  assert.equal(state.events.at(-1).text, "Later reply");
  assert.equal(env.reconcileSentMessages(state), false);

  // 7. Failure retains the draft, sets the error feedback, and adds no sent copy.
  message.value = state.draft = "Will fail";
  state.draftGeneration = "gen-1";
  const failSend = env.sendMessage();
  requests.shift().reject({ status: 503 });
  await failSend;
  assert.equal(state.sentMessages.length, 0);
  assert.equal(message.value, "Will fail");
  assert.equal(state.draft, "Will fail");
  assert.equal(state.feedback.error, true);
  assert.ok(state.feedback.text.length > 0);

  // 8. Copies stay isolated to their session and generation.
  message.value = state.draft = "Only for codex";
  state.draftGeneration = "gen-1";
  const crossSend = env.sendMessage();
  env.active = other;
  env.renderEvents(otherState, true);
  requests.shift().resolve();
  await crossSend;
  assert.equal(otherState.sentMessages.length, 0);
  assert.equal(events.children.some(row => row.text === "Only for codex"), false);
  assert.equal(state.sentMessages.length, 1);
  assert.equal(env.recordSentMessage(state, "Stale", "old-gen"), false);
  env.clearSentMessages(state);
  assert.equal(state.sentMessages.length, 0);
}

test().then(() => console.log("Send keeps focus and preserves new drafts when delivery succeeds or fails."))
  .catch(error => { console.error(error); process.exitCode = 1; });

{
  const { env } = openComposer();
  let cancellations = 0;
  env.window = { speechSynthesis: {
    getVoices: () => [{ localService: true }], speak() {}, cancel() { cancellations++; },
  } };
  env.SpeechSynthesisUtterance = class {};
  vm.runInNewContext(declarations(["playMessage"]), env);
  const button = {};
  env.playMessage(button, "Private reply");
  assert.equal(button.textContent, "Stop");
  env.accessRequired();
  assert.equal(cancellations, 1, "access loss must stop private audio");
  assert.equal(button.textContent, "Play");
}

(async () => {
  const { env } = openComposer();
  let voices = [];
  const spoken = [];
  const notices = [];
  const listeners = new Map();
  let cancellations = 0;
  env.setTimeout = setTimeout;
  env.clearTimeout = clearTimeout;
  env.setNotice = (text, error) => notices.push({ text, error });
  env.window = { speechSynthesis: {
    getVoices: () => voices,
    addEventListener(type, fn) { listeners.set(type, [...(listeners.get(type) ?? []), fn]); },
    removeEventListener(type, fn) {
      listeners.set(type, (listeners.get(type) ?? []).filter(item => item !== fn));
    },
    speak(speech) { spoken.push(speech.text); },
    cancel() { cancellations++; spoken.push(null); },
  } };
  env.SpeechSynthesisUtterance = class { constructor(text) { this.text = text; } };
  vm.runInNewContext(declarations(["playMessage"]), env);

  // Empty voices on first tap wait once for voiceschanged and speak once loaded.
  const first = {};
  env.playMessage(first, "First");
  assert.equal(first.textContent, "Stop");
  assert.equal(notices.length, 0);
  assert.equal((listeners.get("voiceschanged") ?? []).length, 1);
  voices = [{ localService: true }];
  for (const fn of [...(listeners.get("voiceschanged") ?? [])]) fn();
  assert.deepEqual(spoken, ["First"]);

  // Switching playback cancels first, defers speak(), and a stop before the timeout cancels it.
  const second = {};
  env.playMessage(second, "Second");
  assert.equal(first.textContent, "Play");
  assert.equal(second.textContent, "Stop");
  assert.equal(cancellations, 1);
  assert.deepEqual(spoken, ["First", null]);
  env.stopPlayback();
  assert.equal(second.textContent, "Play");
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.deepEqual(spoken, ["First", null, null]);

  // Switching playback without interrupting completes speech after the 0 ms timeout.
  env.playMessage(first, "Keep playing");
  assert.deepEqual(spoken, ["First", null, null, "Keep playing"]);
  env.playMessage(second, "Queued next");
  assert.deepEqual(spoken, ["First", null, null, "Keep playing", null]);
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.deepEqual(spoken, ["First", null, null, "Keep playing", null, "Queued next"]);
  env.stopPlayback();

  // One empty voiceschanged retry stops once with a notice instead of waiting forever.
  voices = [];
  env.playMessage(first, "Missing");
  for (const fn of [...(listeners.get("voiceschanged") ?? [])]) fn();
  assert.equal(first.textContent, "Play");
  assert.equal((listeners.get("voiceschanged") ?? []).length, 0);
  assert.equal(notices.at(-1)?.error, true);

  // Stopping while still waiting for voiceschanged removes the listener cleanly.
  env.playMessage(first, "Canceled before voices");
  assert.equal((listeners.get("voiceschanged") ?? []).length, 1);
  env.stopPlayback();
  assert.equal(first.textContent, "Play");
  assert.equal((listeners.get("voiceschanged") ?? []).length, 0);
})().catch(error => { console.error(error); process.exitCode = 1; });
