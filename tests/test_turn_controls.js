const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const { declarations } = require("./web_source.js");
const code = "let workingClock = null; let workingSince = null;\n" + declarations(["sessionStatus",
  "showWorkingTime", "workSince", "showWork", "renderSessionStatus", "setSessionStatus", "renderTurnControls",
  "STALE_DRAFT", "sendBlockReason", "visibleBlockReason", "renderActivity"]);
const statusElements = {
  "session-status": { dataset: {}, classList: { toggle(name, on) { statusElements["session-status"].covered = on; } } }, "session-status-text": {}, "working-dots": {}, "working-time": { hidden: true },
  "status-dot": { dataset: {} },
};
let now = 1_000_000;
let tick;
// The last row of the conversation, as rows.js draws it: a line of steps or a message.
const clock = {};
const line = { dataset: {}, classList: { contains: name => name === "activity" }, querySelector: () => clock };
const bubble = { classList: { contains: () => false } };
const events = {
  lastElementChild: bubble,
  querySelector: () => line.dataset.live ? clock : null, querySelectorAll: () => line.dataset.live ? [line] : [],
};
const env = {
  events, conversationHistory: { scrollHeight: 100, scrollTop: 0, clientHeight: 100 },
  Date: { now: () => now },
  setInterval(callback) { tick = callback; return 1; },
  clearInterval() { tick = null; },
  element: id => statusElements[id],
  sendButton: {}, stopButton: {},
  activityStatus: {}, notice: { hidden: true }, active: { id: "codex" }, message: { value: "" },
  textElement: (tag, text) => ({
    tag, text, children: [], listeners: {},
    append(...nodes) { this.children.push(...nodes); },
    addEventListener(name, fn) { this.listeners[name] = fn; },
  }),
};
vm.createContext(env);
const view = fs.readFileSync(path.join(__dirname, "../parlor_room/web/messages/transcript-view.js"), "utf8");
vm.runInContext(declarations(["isToolStep", "isStep", "elapsedLabel"], view), env);
vm.runInContext(code, env);
const state = { connection: "connected", generation: "g", status: "Connected" };
state.controls = { active: true, queued: ["Message"], stop: "stop-token" };
env.renderActivity(state, "Codex");
env.renderTurnControls(state);
env.renderSessionStatus(state, "Codex");
assert.equal(statusElements["session-status-text"].textContent, "Working");
assert.equal(statusElements["session-status"].hidden, false);
assert.equal(statusElements["status-dot"].dataset.state, "working");
assert.equal(statusElements["status-dot"].title, "Codex is working");
assert.equal(statusElements["working-dots"].hidden, false);
assert.equal(statusElements["working-time"].hidden, true);
assert.equal(env.stopButton.hidden, false);
env.message.value = "Next idea";
env.renderTurnControls(state);
assert.equal(env.stopButton.hidden, false);
env.message.value = "";
state.events = [
  { id: 1, kind: "tool", role: "system", text: "old step" },
  { id: 2, kind: "message", role: "user", text: "Go" },
  { id: 3, kind: "tool", role: "system", text: "ls /secret-looking/path" },
  { id: "peer", kind: "peer", role: "user", text: "Another session replied" },
  { id: 4, kind: "message", role: "assistant", text: "Looking" },
  { id: 5, kind: "notice", role: "system", text: "Tool failed: exit 1" },
];
env.renderSessionStatus(state, "Codex");
assert.equal(statusElements["session-status"].covered, false, "a bubble is last: the row below it says that the agent works");
events.lastElementChild = line;
env.renderSessionStatus(state, "Codex");
assert.equal(statusElements["session-status"].covered, true, "a line of steps is last: it says so itself");
assert.equal(line.dataset.live, "true");
state.turnStartedAt = 939;
env.renderSessionStatus(state, "Codex");
assert.equal(statusElements["working-time"].textContent, "· 1m 01s");
now += 2000;
tick();
assert.equal(statusElements["working-time"].textContent, "· 1m 03s");
assert.equal(clock.textContent, "· 1m 03s", "both have the same time");
state.events[4].timestamp = 990;
env.renderSessionStatus(state, "Codex");
assert.equal(clock.textContent, "· 12s", "the time counts from the last bubble of the turn");
delete state.events[4].timestamp;
env.renderSessionStatus(state, "Codex");
assert.equal(env.elapsedLabel(7209), "2h 00m 09s");
state.connection = "stalled";
env.renderSessionStatus(state, "Codex");
assert.match(statusElements["session-status-text"].textContent, /No recent updates/);
assert.equal(statusElements["working-dots"].hidden, true);
assert.equal(statusElements["working-time"].hidden, true);
assert.equal(tick, null);
assert.equal(line.dataset.live, undefined, "the finished line, in the same place");
assert.equal(statusElements["session-status"].covered, false);
console.log("One line says that the agent works: the last line of steps, or the row below the last bubble.");
state.connection = "connected";
now += 3000;
env.renderSessionStatus(state, "Codex");
assert.equal(statusElements["working-time"].textContent, "· 1m 06s");
state.turnStartedAt = 1004;
env.renderSessionStatus(state, "Codex");
assert.equal(statusElements["working-time"].textContent, "· 1s");
assert.equal(env.sessionStatus({ connection: "connected", status: "Codex unavailable" }, "Codex")[1],
  "Codex is unreachable");
assert.equal(env.stopButton.hidden, false);

const html = fs.readFileSync(path.join(__dirname, "../parlor_room/web/index.html"), "utf8");
const composer = html.match(/<form id="composer"[\s\S]*?<\/form>/)?.[0];
assert.match(composer, /type="button" id="stop-turn"/);
assert.match(composer, /type="submit" id="send"/);
assert.match(composer, /<textarea id="message"[^>]*autocorrect="on"[^>]*spellcheck="true"/);
console.log("Stop and Send are separate controls in the message composer.");
const header = html.match(/<header class="topbar">[\s\S]*?<\/header>/)?.[0];
assert.match(header, /id="open-sessions"/);
assert.match(header, /id="session-title"/);
assert.match(header, /id="status-dot"/);
assert.match(header, /id="app-menu"[\s\S]*id="open-text-size"/);
assert.doesNotMatch(header, /session-status-text|working-dots|stop-turn|send-now/);
const historyMarkup = html.match(/<section class="history"[\s\S]*?<\/section>/)?.[0];
assert.match(historyMarkup, /id="events"[\s\S]*id="session-status"[\s\S]*id="working-dots"/);
assert.doesNotMatch(html, /<nav[^>]*class="[^"]*tab/);
console.log("The header holds only the back arrow, name, status dot and menu; the working row follows the last message.");
const lifecycle = declarations(["STALL_MS", "STALE_DRAFT", "selectSession", "suspendConnection", "suspendPage",
  "resumeConnection", "connectSession", "showDraftRecovery"]);
let stream;
let timeout;
const lifecycleState = { draft: "", events: [], pending: [], resolved: new Set() };
const lifecycleDoc = { hidden: false };
const lifecycleComposer = { blur() { lifecycleDoc.activeElement = null; } };
const lifecycleEnv = {
  source: null, active: null, document: lifecycleDoc, message: lifecycleComposer,
  window: { matchMedia: () => ({ matches: true }) },
  sessions: [{ id: "codex", label: "Codex" }], states: new Map([["codex", lifecycleState]]),
  drawer: { close() {} }, approvals: { replaceChildren() {} }, element: () => ({}),
  renderFooter() {}, renderSessions() {}, renderEvents() {}, request: async () => ({}), rememberSession() {},
  setTimeout(callback, delay) {
    if (delay === 8000) timeout = callback;
    return delay;
  },
  clearTimeout() {},
  EventSource: class {
    constructor() { this.listeners = {}; stream = this; }
    close() { this.closed = true; }
    addEventListener(name, fn) { this.listeners[name] = fn; }
  },
};
vm.runInNewContext(lifecycle + '\nselectSession("codex");', lifecycleEnv);
stream.listeners.snapshot({ data: JSON.stringify({ status: "Working", controls: { active: true } }) });
assert.equal(lifecycleState.connection, "connected");
timeout();
assert.equal(lifecycleState.connection, "stalled");
stream.listeners.heartbeat();
assert.equal(lifecycleState.connection, "connected");
console.log("A heartbeat restores the live status after updates stall.");

// A stream that stays open but silent never fires an error: the page replaces it, with no reload.
timeout();
assert.equal(lifecycleState.connection, "stalled");
const silentStream = stream;
timeout();
assert.equal(silentStream.closed, true);
assert.notEqual(stream, silentStream);
assert.equal(lifecycleState.connection, "connecting");
silentStream.listeners.heartbeat();
assert.equal(lifecycleState.connection, "connecting");
const connectingStream = stream;
timeout();
assert.equal(connectingStream.closed, true, "a new stream that never answers is replaced too");
assert.notEqual(stream, connectingStream);
stream.listeners.snapshot({ data: JSON.stringify({ status: "Connected", send: true, generation: "same" }) });
assert.equal(lifecycleState.connection, "connected");
console.log("A silent or never-answering stream is replaced, so Send recovers without a page reload.");

const originalStream = stream;
lifecycleEnv.message.value = lifecycleState.draft = "Keep this draft";
lifecycleDoc.activeElement = lifecycleComposer;
lifecycleEnv.suspendConnection();
assert.equal(lifecycleDoc.activeElement, lifecycleComposer);
lifecycleDoc.hidden = true;
lifecycleEnv.suspendPage();
assert.equal(lifecycleDoc.activeElement, null);
assert.equal(originalStream.closed, true);
assert.equal(lifecycleState.connection, "disconnected");
lifecycleEnv.resumeConnection();
assert.equal(stream, originalStream);
lifecycleEnv.document.hidden = false;
lifecycleEnv.resumeConnection();
const resumedStream = stream;
assert.notEqual(resumedStream, originalStream);
lifecycleEnv.resumeConnection();
assert.equal(stream, resumedStream);
originalStream.listeners.snapshot({ data: JSON.stringify({ status: "Old snapshot" }) });
assert.equal(lifecycleState.connection, "connecting");
resumedStream.listeners.snapshot({ data: JSON.stringify({ status: "Connected", send: true, generation: "same" }) });
assert.equal(lifecycleState.connection, "connected");
assert.equal(lifecycleState.lastGeneration, "same");
assert.equal(lifecycleEnv.message.value, "Keep this draft");
assert.equal(lifecycleDoc.activeElement, null);
console.log("Returning to a visible page opens a fresh stream and preserves the draft. Touch users tap to reopen the keyboard.");

lifecycleDoc.hidden = true;
lifecycleEnv.connectSession();
assert.equal(resumedStream.closed, true);
assert.equal(stream, resumedStream, "a hidden page must not create a new stream");
lifecycleDoc.hidden = false;
lifecycleEnv.resumeConnection();
assert.notEqual(stream, resumedStream);

// The entry's kind picks the stream. A room's snapshot goes to the store with the server's keys, never to the
// one-to-one conversation, and its connection goes through the same states as a session's.
const opened = [];
const roomState = { draft: "", events: [], pending: [], resolved: new Set() };
const chatState = { draft: "", events: [], pending: [], resolved: new Set() };
let rooms = {};
let silence;
let drawn = 0;
const kindEnv = {
  source: null, active: null, document: { hidden: false }, message: { value: "" }, console: { info() {} },
  sessions: [{ id: "codex", label: "Codex", kind: "session" }, { id: "side table", label: "Side table", kind: "room" }],
  states: new Map([["codex", chatState], ["side table", roomState]]),
  drawer: { close() {} }, approvals: { replaceChildren() {} }, element: () => ({}), stopPlayback() {},
  renderFooter() {}, renderSessions() {}, renderEvents() { drawn += 1; }, request: async () => ({}), rememberSession() {},
  roomsSlice: { update(change) { rooms = change(rooms); } },
  setTimeout(callback) { silence = callback; return 1; },
  clearTimeout() {},
  EventSource: class {
    constructor(url) { this.url = url; this.listeners = {}; opened.push(this); }
    close() { this.closed = true; }
    addEventListener(name, fn) { this.listeners[name] = fn; }
  },
};
vm.runInNewContext(declarations(["STALL_MS", "STALE_DRAFT", "writeRoom", "selectSession", "suspendConnection",
  "connectSession"]) + '\nselectSession("side table");', kindEnv);
assert.equal(opened[0].url, "/api/room/events?room=side%20table");
assert.equal(rooms["side table"].connection, "connecting");
drawn = 0;
const roomSnapshot = { room_generation: "r1", messages: [{ seq: 1, body: "Hello" }], earlier: null };
opened[0].listeners.snapshot({ data: JSON.stringify(roomSnapshot) });
assert.deepEqual(JSON.parse(JSON.stringify(rooms)), { "side table": { ...roomSnapshot, connection: "connected" } });
assert.equal(drawn, 0, "a room's snapshot draws nothing in the one-to-one conversation");
assert.equal(roomState.connection, "connected");
silence();
assert.equal(rooms["side table"].connection, "stalled");
assert.equal(rooms["side table"].messages.length, 1, "a stall keeps the messages");
opened[0].listeners.heartbeat();
assert.equal(rooms["side table"].connection, "connected");
const heldRoom = rooms["side table"];
kindEnv.selectSession("codex");
assert.equal(opened[0].closed, true, "a switch closes the room's stream");
assert.equal(opened[1].url, "/api/events?session=codex");
opened[1].listeners.snapshot({ data: JSON.stringify({ status: "Connected", send: true, generation: "g1", events: [{ id: 1 }] }) });
assert.equal(chatState.events.length, 1);
assert.equal(rooms["side table"], heldRoom, "a session's snapshot writes no room");
kindEnv.selectSession("side table");
kindEnv.suspendConnection();
assert.equal(rooms["side table"].connection, "disconnected");
console.log("The active entry's kind picks a session's or a room's stream.");
