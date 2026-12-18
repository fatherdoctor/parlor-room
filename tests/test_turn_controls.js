const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const { declarations } = require("./web_source.js");
const code = "let workingClock = null; let workingSince = null;\n" + declarations(["sessionStatus", "elapsedLabel",
  "showWorkingTime", "turnSteps", "renderSessionStatus", "setSessionStatus", "renderTurnControls", "queuedRow",
  "STALE_DRAFT", "sendBlockReason", "visibleBlockReason", "renderActivity", "reconcileSubmission"]);
const queueItems = { dataset: {}, replaceChildren(...rows) { this.rows = rows; } };
const statusElements = {
  "session-status": { dataset: {} }, "session-status-text": {}, "working-dots": {}, "working-time": { hidden: true },
  "working-steps": {}, "status-dot": { dataset: {} },
};
let now = 1_000_000;
let tick;
const env = {
  Date: { now: () => now },
  setInterval(callback) { tick = callback; return 1; },
  clearInterval() { tick = null; },
  element: id => statusElements[id],
  sendButton: {}, stopButton: {}, runButton: {}, queue: {}, queueCount: {}, queueItems,
  turnControls: {}, activityStatus: {}, notice: { hidden: true }, active: { id: "codex" }, message: { value: "" },
  queueEditor: { showModal() { this.open = true; } }, queueEditText: {}, queueEditNotice: {},
  textElement: (tag, text) => ({
    tag, text, children: [], listeners: {},
    append(...nodes) { this.children.push(...nodes); },
    addEventListener(name, fn) { this.listeners[name] = fn; },
  }),
};
vm.createContext(env);
const view = fs.readFileSync(path.join(__dirname, "../parlor_room/web/transcript-view.js"), "utf8");
vm.runInContext(view.slice(view.indexOf("export function isToolStep("), view.indexOf("export const rowClock")).replace("export ", ""), env);
vm.runInContext(code, env);
const state = { connection: "connected", generation: "g", status: "Connected", sending: true };
env.renderActivity(state, "Codex");
assert.equal(env.activityStatus.textContent, "Sending…");
state.sending = false;
state.submission = { generation: "g", text: "Message", preview: "Message", previous: new Set(["old"]) };
env.renderActivity(state, "Codex");
env.renderTurnControls(state);
assert.equal(env.activityStatus.textContent, "Message queued. Waiting for Codex.");
assert.equal(queueItems.rows[0].text, "Message");
assert.equal(env.sendButton.title, "Queue message");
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
assert.equal(statusElements["working-steps"].hidden, true);
assert.equal(env.sendButton.hidden, true);
env.message.value = "Next idea";
env.renderTurnControls(state);
assert.equal(env.sendButton.hidden, false);
env.message.value = "";
state.events = [
  { id: 1, kind: "tool", role: "system", text: "old step" },
  { id: 2, kind: "message", role: "user", text: "Go" },
  { id: 3, kind: "tool", role: "system", text: "ls /secret-looking/path" },
  { id: 4, kind: "message", role: "assistant", text: "Looking" },
  { id: 5, kind: "notice", role: "system", text: "Tool failed: exit 1" },
];
env.renderSessionStatus(state, "Codex");
assert.equal(statusElements["working-steps"].hidden, false);
assert.equal(statusElements["working-steps"].textContent, "· 2 steps");
assert.doesNotMatch(statusElements["working-steps"].textContent, /secret/);
console.log("The working row counts this turn's steps without showing their text.");
state.turnStartedAt = 939;
env.renderSessionStatus(state, "Codex");
assert.equal(statusElements["working-time"].textContent, "· 1m 01s");
now += 2000;
tick();
assert.equal(statusElements["working-time"].textContent, "· 1m 03s");
assert.equal(env.elapsedLabel(7209), "2h 00m 09s");
state.connection = "stalled";
env.renderSessionStatus(state, "Codex");
assert.match(statusElements["session-status-text"].textContent, /No recent updates/);
assert.equal(statusElements["working-dots"].hidden, true);
assert.equal(statusElements["working-time"].hidden, true);
assert.equal(tick, null);
state.connection = "connected";
now += 3000;
env.renderSessionStatus(state, "Codex");
assert.equal(statusElements["working-time"].textContent, "· 1m 06s");
state.turnStartedAt = 1004;
env.renderSessionStatus(state, "Codex");
assert.equal(statusElements["working-time"].textContent, "· 1s");
assert.equal(env.sessionStatus({ connection: "connected", status: "Codex unavailable" }, "Codex")[1],
  "Codex is unreachable");
assert.equal(queueItems.rows.length, 1);
assert.equal(env.stopButton.hidden, false);
state.controls.queued = [];
env.reconcileSubmission(state, [{ id: "old", role: "user", text: "Message" }]);
assert(state.submission);
env.reconcileSubmission(state, [{ id: "new", role: "user", text: "Message" }]);
assert.equal(state.submission, null);
state.controls = { active: false, queued: ["Next"], run: "run-token" };
env.renderTurnControls(state);
assert.equal(env.stopButton.hidden, true);
assert.equal(env.sendButton.hidden, false);
assert.equal(env.runButton.hidden, false);
state.controls.entries = [{ token: "entry", preview: "Next", text: "Full queued text" }];
env.renderTurnControls(state);
const actions = queueItems.rows[0].children[0].children;
assert.deepEqual(actions.map(button => button.text), ["Edit", "Remove"]);
actions[0].listeners.click();
assert.equal(env.queueEditor.open, true);
assert.equal(env.queueEditText.value, "Full queued text");
console.log("Sending, queued, and working states remain visible. Queued messages have Edit and Remove controls.");
state.submission = null;
state.canSend = true;
env.renderSessionStatus(state, "Codex");
assert.equal(statusElements["working-dots"].hidden, true);
assert.equal(statusElements["working-time"].hidden, true);
assert.equal(statusElements["working-steps"].hidden, true);
assert.equal(statusElements["session-status"].hidden, true);
assert.equal(statusElements["status-dot"].dataset.state, "ready");
console.log("Sending, queued, and working states remain visible until the matching message appears.");

const html = fs.readFileSync(path.join(__dirname, "../parlor_room/web/index.html"), "utf8");
const composer = html.match(/<form id="composer"[\s\S]*?<\/form>/)?.[0];
assert.match(composer, /type="button" id="stop-turn"/);
assert.match(composer, /type="submit" id="send"/);
assert.match(composer, /<textarea id="message"[^>]*autocorrect="on"[^>]*spellcheck="true"/);
console.log("Stop and Queue are separate controls in the message composer.");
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
  source: null, active: null, document: lifecycleDoc, message: lifecycleComposer, queueEditText: {},
  window: { matchMedia: () => ({ matches: true }) },
  sessions: [{ id: "codex", label: "Codex" }], states: new Map([["codex", lifecycleState]]),
  drawer: { close() {} }, approvals: { replaceChildren() {} }, element: () => ({}),
  renderFooter() {}, renderSessions() {}, renderEvents() {}, request: async () => ({}), rememberSession() {},
  reconcileSubmission: env.reconcileSubmission,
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
