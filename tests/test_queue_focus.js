const assert = require("node:assert/strict");
const vm = require("node:vm");

const { declarations, moduleScript } = require("./web_source.js");
const SEND = ["answered", "SEND_ANSWER_MS", "keepStaleDraft", "sendMessage", "showOwnMessage", "mayTakeNext", "emptyOutbox", "put", "sendAgain"];
const outbox = moduleScript("messages/ui-outbox.js");
// Everything that waits for an answer has run.
// An array of the page's own context, as one of this file.
const plain = value => JSON.parse(JSON.stringify(value));
const settled = () => new Promise(resolve => setImmediate(resolve));
const code = outbox + declarations(["stopPlayback", "accessRequired", "closeStream", "STALE_DRAFT", "STALE_DRAFT_KEPT", "sendBlockReason",
  "logBlockReason", "syncComposer", "showDraftRecovery", ...SEND]);

// Stands in for ComposerBox, which tests/test_composer_phone_width.js checks in a browser: it puts what the box
// would show on the plain objects of `env`.
function fakeBox(env) {
  return ({ disabled, placeholder, reason }) => {
    Object.assign(env.message, { disabled, placeholder });
    Object.assign(env.sendButton, { hidden: disabled, title: reason || "Send" });
    if (reason) env.sendButton.setAttribute("aria-disabled", "true");
    else env.sendButton.removeAttribute("aria-disabled");
  };
}

function openComposer() {
  const active = { id: "codex", label: "Codex", send: true };
  const state = {
    draft: "First", draftGeneration: "session", generation: "session", connection: "connected",
    canSend: true, events: [], recoveredDrafts: [],
  };
  const message = {
    value: state.draft, focused: false,
    set disabled(value) { this.locked = value; if (value) this.focused = false; },
    get disabled() { return this.locked; },
    focus() { if (!this.disabled) this.focused = true; },
  };
  const requests = [];
  const timers = [];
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
    crypto, source: null, sessions: [active], drawer: { close() {} },
    stopButton: {},
    approvals: { replaceChildren() {} }, events: { replaceChildren() {} },
    setTimeout: (act, ms) => timers.push([act, ms]), clearTimeout() {},
    renderEvents() {}, conversationHistory: {}, turnControls: {}, activityStatus: {}, setNotice() {}, setSessionStatus() {}, renderSessions() {},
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
  return { env, state, message, requests, timers, list, recovery, typeNext };
}

async function test() {
  for (const answer of [{ delivery: "confirmed" }, null, new Error("No answer")]) {
    const { env, state, message, requests } = openComposer();
    message.blur = () => assert.fail("the keyboard stays open for the next message");
    env.sendMessage();
    assert.equal(message.value, "", "the box is empty at once");
    assert.equal(message.focused, true);
    assert.equal(env.sendButton.title, "Type a message to send.");
    assert.deepEqual(plain(state.outbox.map(copy => [copy.text, copy.delivery])), [["First", "sent"]], "and the message has a row");
    assert.equal(requests[0].url, "/api/send");
    assert.equal(requests[0].data.text, "First");
    if (answer instanceof Error) requests[0].reject(answer);
    else requests[0].resolve(answer);
    await settled();
    assert.equal(message.value, "", "no answer writes into the box");
    assert.equal(message.focused, true);
    assert.equal(state.outbox[0].delivery, answer instanceof Error ? "unsure" : answer ? "delivered" : "sent");
    assert.equal(requests.length, 1, "nothing is sent again by itself");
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

  // Two messages in a row: the second waits for the answer of the first, and both have a row.
  const page = openComposer();
  page.env.sendMessage();
  page.typeNext();
  page.env.sendMessage();
  assert.equal(page.message.value, "");
  assert.deepEqual(plain(page.state.outbox.map(copy => copy.text)), ["First", "Second"]);
  assert.deepEqual(page.requests.map(({ data }) => data.text), ["First"]);
  page.message.value = page.state.draft = "Third, not sent yet";
  page.requests[0].reject({ status: 503 });
  await settled();
  assert.deepEqual(page.requests.map(({ data }) => data.text), ["First", "Second"]);
  page.requests[1].resolve({ delivery: "confirmed" });
  await settled();
  assert.equal(page.message.value, "Third, not sent yet");
  assert.deepEqual(plain(page.state.outbox.map(copy => [copy.text, copy.delivery])), [["First", "unsure"], ["Second", "delivered"]]);
  assert.equal(page.recovery.hidden, true);

  // A refusal comes before anything is typed: one press sends the message again, as the newest one.
  const refused = openComposer();
  refused.env.sendMessage();
  refused.requests[0].reject({ status: 409 });
  await settled();
  const [copy] = refused.state.outbox;
  assert.deepEqual([copy.delivery, copy.line], ["unsent", "Not sent. Tap to try again"]);
  refused.state.generation = "next";
  refused.env.sendAgain(refused.state, copy);
  assert.deepEqual(refused.requests.map(({ data }) => [data.text, data.generation]), [["First", "session"], ["First", "next"]]);
  refused.requests[1].reject({ status: 422, message: "The agent has ended." });
  await settled();
  assert.deepEqual(plain(refused.state.outbox.map(({ delivery, line }) => [delivery, line])),
    [["unsent", "Not sent. The agent has ended. Tap to try again"]]);

  // Nobody knows: one press asks, and only the second one can type the message a second time.
  const lost = openComposer();
  lost.env.sendMessage();
  lost.requests[0].reject({});
  await settled();
  const [unsure] = lost.state.outbox;
  assert.deepEqual([unsure.delivery, unsure.line], ["unsure", "Not sure it arrived. Look before you send it again"]);
  lost.env.sendAgain(lost.state, unsure);
  assert.equal(unsure.line, "Tap again to send it once more");
  assert.equal(lost.requests.length, 1);
  unsure.asked -= 60000;
  lost.env.sendAgain(lost.state, unsure);
  assert.equal(lost.requests.length, 1, "a press a minute later asks again");
  lost.state.connection = "disconnected";
  lost.env.sendAgain(lost.state, unsure);
  assert.equal(lost.requests.length, 1, "nothing goes out without a connection");
  lost.state.connection = "connected";
  lost.env.sendAgain(lost.state, unsure);
  assert.equal(lost.requests.length, 2);
  assert.equal(lost.state.outbox.length, 1);

  // A connection that breaks without a word gives no answer at all. The messages behind it do not wait for ever.
  const silent = openComposer();
  silent.env.sendMessage();
  silent.typeNext();
  silent.env.sendMessage();
  const [[giveUp, limit]] = silent.timers;
  assert.equal(limit, 15000);
  giveUp();
  await settled();
  assert.equal(silent.state.outbox[0].delivery, "unsure");
  assert.deepEqual(silent.requests.map(({ data }) => data.text), ["First", "Second"]);

  const offline = openComposer();
  offline.env.navigator = { onLine: false };
  offline.env.sendMessage();
  await settled();
  assert.equal(offline.requests.length, 0);
  assert.equal(offline.state.outbox[0].delivery, "unsent", "a device without a network knows that nothing left");

  const expiredPage = openComposer();
  expiredPage.env.sendMessage();
  expiredPage.typeNext();
  expiredPage.requests[0].reject({ status: 401 });
  await settled();
  assert.equal(expiredPage.env.states.size, 0);
  assert.equal(expiredPage.message.disabled, true);
  assert.equal(expiredPage.recovery.hidden, false);
  assert.equal(expiredPage.recovery.open, true);
  assert.deepEqual(expiredPage.list.items.map(item => item.text), ["First", "Second"]);

  await testSentCopies();
}

async function testSentCopies() {
  const sentCode = outbox + declarations([
    "renderEvents", "sameTranscriptEvent", "STALE_DRAFT", "STALE_DRAFT_KEPT", "sendBlockReason",
    "logBlockReason", "syncComposer", ...SEND,
  ]);
  const primary = { id: "codex", label: "Codex", send: true };
  const other = { id: "claude", label: "Claude", send: true };
  const state = {
    draft: "Repeat", draftGeneration: "gen-1", generation: "gen-1", connection: "connected",
    canSend: true, feedback: null, recoveredDrafts: [],
    controls: { active: true, stop: "stop-1" },
    events: [{ id: "u0", role: "user", kind: "message", text: "Repeat" }],
    outbox: [], matchedEventIds: new Set(),
  };
  const otherState = {
    draft: "", draftGeneration: null, generation: "other-1", connection: "connected",
    canSend: true, feedback: null, recoveredDrafts: [],
    events: [], outbox: [], matchedEventIds: new Set(),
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
    crypto, message, sendButton, events, conversationHistory, element: () => ({}),
    document: { activeElement: null },
    isStep: () => false,
    hasPeerResultChanges: () => false,
    eventRows: (items, open, from = 0) => items.slice(from).map(item => ({
      id: item.id, role: item.role, text: item.text, delivery: item.delivery ?? null,
    })),
    setTimeout: () => 0, clearTimeout() {},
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

  const rows = () => events.children.map(row => [row.text, row.delivery]);
  const press = text => {
    state.answerPending = false; // As after the next snapshot.
    message.value = state.draft = text;
    state.draftGeneration = "gen-1";
    env.sendMessage();
  };
  const send = async (text, answer = { delivery: "pending" }) => {
    press(text);
    requests.shift().resolve(answer);
    await settled();
    assert.equal(state.answerPending, answer.delivery === "pending");
  };
  const arrives = (id, text, extra = {}) => {
    state.events = [...state.events, { id, role: "user", kind: "message", text, ...extra }];
    const changed = env.reconcileOutbox(state);
    env.renderEvents(state);
    return changed;
  };

  // 1. The row is there before the server answers, at the end of the conversation and in sight. An equal text of before
  // is not it. The answer changes the mark alone.
  press("Repeat");
  assert.deepEqual(rows(), [["Repeat", null], ["Repeat", "sent"]]);
  assert.equal(conversationHistory.scrollTop, 400);
  conversationHistory.scrollTop = 40;
  message.value = state.draft = "Next draft";
  requests.shift().resolve({ delivery: "confirmed" });
  await settled();
  assert.deepEqual(rows(), [["Repeat", null], ["Repeat", "delivered"]]);
  assert.equal(conversationHistory.scrollTop, 40, "a reader who scrolled up stays there");
  assert.equal(message.value, "Next draft");
  assert.equal(message.focused, true);
  assert.equal(state.controls.stop, "stop-1");

  // 2. Earlier history and entries of other sessions are not the message. Each new entry takes the place of one.
  await send("Repeat");
  state.older = [{ id: "old-1", role: "user", kind: "message", text: "Repeat" }];
  assert.equal(arrives("peer-1", "Repeat", { kind: "peer" }), false);
  assert.equal(state.outbox.length, 2);
  assert.equal(arrives("u1", "Repeat"), true);
  assert.equal(state.outbox.length, 1);
  assert.equal(env.reconcileOutbox(state), false, "an entry that was matched takes no second message");
  assert.equal(arrives("u2", "Repeat"), true);
  assert.equal(state.outbox.length, 0);
  assert.deepEqual(rows().filter(([, delivery]) => delivery), [["Repeat", "delivered"], ["Repeat", "delivered"]], "the mark stays");
  state.older = undefined;

  // 3. One entry can bring several messages, joined with a line break and nothing else.
  await send("First");
  await send("Second");
  for (const [id, text] of [["bad-1", "First\n\nSecond"], ["bad-2", "First Second"], ["bad-3", "First\nSecond\nThird"]]) {
    assert.equal(arrives(id, text), false, text);
  }
  assert.equal(arrives("u3", "First\nSecond"), true);
  assert.equal(state.outbox.length, 0);

  // 4. The transcript can be faster than the answer.
  press("Race");
  arrives("u4", "Race");
  requests.shift().resolve({ delivery: "confirmed" });
  await settled();
  assert.equal(state.outbox.length, 0);
  assert.equal(rows().filter(([text]) => text === "Race").length, 1, "never two rows");

  // 5. A message that waits has not left, so an equal text from the terminal is not it.
  press("One");
  press("Yes");
  assert.equal(arrives("typed", "Yes"), false);
  requests.shift().resolve({ delivery: "confirmed" });
  await settled();
  assert.equal(env.reconcileOutbox(state), false);
  requests.shift().resolve({ delivery: "pending" });
  await settled();
  arrives("u5", "One");
  arrives("u6", "Yes ");
  assert.equal(state.outbox.length, 0, "other spaces at the end are the same text");

  // 6. A message stays in its session, and in its conversation.
  press("Only for codex");
  env.active = other;
  env.renderEvents(otherState, true);
  requests.shift().resolve({ delivery: "pending" });
  await settled();
  assert.equal(otherState.outbox.length, 0);
  assert.equal(events.children.some(row => row.text === "Only for codex"), false);
  assert.equal(state.outbox.length, 1);
  env.holdOutbox(state);
  assert.equal(state.outbox.length, 0);
  env.reconcileOutbox(state);
  assert.equal(state.outbox.length, 1, "the same conversation again");
  env.holdOutbox(state);
  state.events = [{ id: "new", role: "assistant", text: "Hello" }];
  env.reconcileOutbox(state);
  assert.equal(state.outbox.length, 0);
  assert.deepEqual([...state.recoveredDrafts], ["Only for codex"], "another conversation: the text is not lost");
}

test().then(() => console.log("Send shows the message at once, keeps the focus and the order, and never sends twice by itself."))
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
