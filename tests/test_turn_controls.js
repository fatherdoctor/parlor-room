const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const { declarations, moduleScript } = require("./web_source.js");
const code = "let workingClock = null; let workingSince = null;\n" + moduleScript("core/status-words.js") + declarations(["sessionStatus",
  "showWorkingTime", "workSince", "showWork", "renderSessionStatus", "setSessionStatus", "renderTurnControls",
  "judgeStop", "STALE_DRAFT", "sendBlockReason", "visibleBlockReason", "renderActivity"]);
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
// The helper count reads the same fields as the rows: the name of a call, and the start of the current turn.
vm.runInContext(declarations(["isToolStep", "isStep", "isToolResult", "toolName", "HELPER_CALLS", "helperCalls",
  "workingNow", "isPromptBoundary", "provenStart", "turnStarts", "helperCount", "elapsedLabel"], view), env);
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
// The working fallback says the number of helper calls that run now, and the rows re-run when the fields of
// visibility change alone: a heartbeat after a stall sends no event, yet the chip and the number must follow.
let redraws = 0;
env.renderEvents = () => { redraws += 1; };
state.events = [
  { id: "u0", kind: "message", role: "user", text: "Go", turn_boundary: true, timestamp: 989 },
  { id: "h1", kind: "tool", role: "system", text: "Task", summary: "Task", call_id: "h1", timestamp: 990 },
];
env.renderSessionStatus(state, "Codex");
assert.equal(statusElements["session-status-text"].textContent, "Working · 1 helper call running", "the open helper has its number");
state.events = [...state.events, { id: "h1r", kind: "tool", role: "system", tool_result: true, call_id: "h1", text: "Done", timestamp: 991 }];
env.renderSessionStatus(state, "Codex");
assert.equal(statusElements["session-status-text"].textContent, "Working", "a closed helper has no number");
const before = redraws;
state.status = "Working";
env.renderSessionStatus(state, "Codex");
assert.equal(redraws, before + 1, "a change of the status alone re-runs the rows");
state.status = "Connected";
env.renderSessionStatus(state, "Codex");
console.log("The working fallback counts the helpers that run, and a status change alone re-runs the rows.");
// The kind and the text for each status of the server. A session that is away keeps the server's own words.
const lostText = "Codex did not come back. Its session does not run.";
for (const [change, kind, text, label = "Codex"] of [
  [{ status: "Codex unavailable" }, "offline", "Codex is unreachable"],
  [{ status: "Provider unavailable" }, "offline", "Codex is unreachable"],
  [{ status: "Session unavailable" }, "offline", "Codex is unreachable"],
  [{ status: "Session moved. Ask the administrator to reconnect it." }, "offline", "Codex is not connected."],
  [{ status: "Reconnecting…" }, "connecting", "Reconnecting…"],
  [{ status: "Reconnecting…", pendingCount: 1, controls: { active: true } }, "connecting", "Reconnecting…"],
  [{ status: lostText }, "offline", lostText],
  [{ status: `Reconnecting ${lostText}` }, "offline", `Reconnecting ${lostText}`],
  [{ status: "Reconnecting…", connection: "disconnected" }, "offline", "Connection lost. Reconnecting…"],
  [{ status: lostText, connection: "disconnected" }, "offline", "Connection lost. Reconnecting…"],
  [{ status: "Terminal status is slow." }, "connecting", "Waiting for Rivet…", "Rivet"],
  [{ status: "Provider is slow." }, "connecting", "Waiting for Codex…"],
  [{ status: "Provider is slow.", pendingCount: 1, controls: { active: true } }, "connecting", "Waiting for Codex…"],
  [{ status: "Connected" }, "ready", "Connected"],
]) {
  assert.deepEqual(Array.from(env.sessionStatus({ connection: "connected", ...change }, label)), [kind, text],
    JSON.stringify(change));
}
// A failed list refresh says nothing about the agents: each row keeps its summary. The notice of the list says it beside an
// older failure, which stands alone again when the list is back.
(async () => {
  const summary = { status: "Connected", lastActivity: 100, newReplies: 2 };
  const row = { id: "rivet", label: "Rivet", summary };
  const older = { text: "An older failure", failed: true };
  let shown = older;
  const listEnv = {
    orderNotice: { update(change) { shown = change(shown); } },
    active: null, namedAt: -Infinity, signedOutShown: false,
    applySiteColor() {}, applySiteLinks() {}, applySitePerson() {}, takeSeen() {}, mergeSessionList() {},
    sessions: [row], moves: [], orderVersion: 0, refreshingSessions: false, document: { hidden: false },
    performance: { now: () => 0 },
    askSeen: () => ({ query: "", asked: new Map() }),
    answered: promise => promise,
    afterDrag: async () => {},
    request: () => Promise.reject(new TypeError("offline")),
    renderSessions() {}, refreshMovedList() {},
  };
  vm.runInNewContext(declarations(["STALE_LIST", "withStaleList", "showStaleList", "clearStaleList", "refreshSessionSummaries"]), listEnv);
  for (let failures = 0; failures < 2; failures += 1) {
    await listEnv.refreshSessionSummaries();
    assert.deepEqual(row.summary, { status: "Connected", lastActivity: 100, newReplies: 2 });
    assert.deepEqual(Array.from(env.sessionStatus({ connection: "connected", status: row.summary.status }, row.label)),
      ["ready", "Connected"]);
    assert.notEqual(shown.text, older.text);
    assert.ok(shown.text.includes(older.text), "the older failure stays readable");
    assert.equal(shown.failed, true);
  }
  listEnv.request = async () => ({ sessions: [row] });
  await listEnv.refreshSessionSummaries();
  assert.deepEqual([shown.text, shown.failed], [older.text, true]);
  let rejectList;
  listEnv.request = () => new Promise((resolve, reject) => { rejectList = reject; });
  const pending = listEnv.refreshSessionSummaries();
  listEnv.sessions = [...listEnv.sessions];
  rejectList(new TypeError("offline"));
  await pending;
  assert.match(shown.text, /again|retry/i, "a list changed during a failed refresh still needs guidance");
})().catch(error => { console.error(error); process.exitCode = 1; });
assert.equal(env.stopButton.hidden, false);

// What the page says after a press of Stop, from the server's answer and the stream.
function openStop() {
  const state = { connection: "connected", generation: "g", canSend: true, status: "Working",
    controls: { active: true, stop: "one" } };
  const page = { state, sent: 0, wait: null };
  const env = {
    active: { id: "codex" }, states: new Map([["codex", state]]), stopButton: {}, accessRequired() {},
    setTimeout(callback) { page.wait = callback; return 1; },
    clearTimeout() { page.wait = null; },
    renderFooter() { env.renderTurnControls(state); },
    request: () => new Promise((resolve, reject) => {
      page.sent += 1;
      page.answer = { resolve, reject };
    }),
  };
  vm.runInNewContext(declarations(["WRITE_OFF", "renderTurnControls", "STOP_WAIT_MS", "turnIsOver", "judgeStop", "stopTurn"]), env);
  page.button = env.stopButton;
  page.press = () => env.stopTurn();
  page.see = change => { Object.assign(state, change); env.renderFooter(); };
  env.renderFooter();
  return page;
}

const taken = page => page.answer.resolve({ ok: true });
const refused = (status, error) => page => page.answer.reject({ status, error });
const lost = page => page.answer.reject(new TypeError("Failed to fetch"));
const sees = change => page => page.see({ connection: "connected", ...change });
const same = sees({});
const over = sees({ status: "Connected", controls: { active: false, stop: null } });
const another = sees({ controls: { active: true, stop: "two" } });
const slow = sees({ status: "Provider is slow.", canSend: false, controls: null });
const breaks = page => page.see({ connection: "disconnected" });
const waits = page => page.wait?.();
// A question is open in the turn, and Stop is still offered: the words after the press are the same.
const asked = sees({ status: "A question is open in the terminal." });
const sentences = ["The turn ended.", "Could not stop: a menu is open.", "Stopped. There is text in the terminal's box."];
const verdicts = [
  ["no answer yet", [], /^Stopping/],
  ["taken, and the turn goes", [taken, same, over], /^Stopped/],
  ["the turn goes before the answer", [over, taken], /^Stopped/],
  ["another turn at once", [taken, another], /^Stopped/],
  ["the same turn after the wait", [taken, same, waits], /still works/],
  ["a question is open, no answer yet", [asked], /^Stopping/],
  ["a question is open, and the turn goes", [asked, taken, over], /^Stopped/],
  ["a question is open, and it stays", [asked, taken, same, waits], /still works/],
  ["the turn ends by itself after that", [taken, waits, over], /^$/],
  ["a slow provider says nothing about the turn", [taken, slow, waits], /^Stopping/],
  ["the stream breaks", [taken, breaks, waits], /^Stopping/],
  ["it is back, and the turn is gone", [taken, breaks, waits, over], /^Stopped/],
  ["it is back, and the turn still works", [taken, breaks, waits, same], /still works/],
  ["writing is off", [refused(409, "write_off")], /writing.*off/i],
  ["conflict while the turn runs", [refused(409)], /stop.*not taken/i],
  ["conflict followed by the end of the turn", [refused(409), over], /turn ended/i],
  ["the session is gone", [refused(404)], /stop.*not taken/i],
  ["the server failed", [refused(503), over], /no answer/i],
  ["the answer is lost", [lost, waits, over], /no answer/],
  ...sentences.map(sentence => [`422: ${sentence}`, [refused(422, sentence), waits, over],
    { test: line => line === sentence }]),
];
(async () => {
  for (const [name, steps, line] of verdicts) {
    const page = openStop();
    void page.press();
    for (const step of steps) {
      step(page);
      await new Promise(resolve => setImmediate(resolve));
      if (page.state.controls?.stop === "one") {
        assert.equal(page.button.disabled, true, `${name}: Stop is gray until the token changes`);
        await page.press();
      }
    }
    assert.equal(page.sent, 1, `${name}: one press for one token`);
    const shown = page.state.feedback?.text ?? "";
    assert.equal(/no answer/i.test(shown), steps.includes(lost) || name === "the server failed", name);
    assert.ok(line.test(shown), `${name}: ${shown}`);
    if (steps.includes(another)) assert.equal(page.button.disabled, false, `${name}: the new turn can be stopped`);
  }
  console.log("The word after Stop follows the server's answer and the stream.");
})().catch(error => { console.error(error); process.exitCode = 1; });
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
  drawer: { close() {} }, approvals: { replaceChildren() {} }, element: () => ({}),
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

// A read that found no row, with more to read above it, never takes the rows of the same conversation off the page.
{
  const ids = list => Array.from(list ?? [], item => item.id);
  const shownRows = [{ id: "a" }, { id: "b" }, { id: "c" }];
  for (const [name, older, next, rows, above, cursor] of [
    ["nothing found, more to read", undefined, { events: [], earlier: "low" }, ["a", "b", "c"], [], "top"],
    ["nothing found below loaded rows", [{ id: "0" }], { events: [], earlier: "low" }, ["a", "b", "c"], ["0"], "top"],
    ["nothing found, nothing to read", undefined, { events: [], earlier: null }, [], [], null],
    ["another conversation", [{ id: "0" }], { events: [], earlier: "low", generation: "g2" }, [], [], "low"],
    ["rows found", undefined, { events: [{ id: "c" }], earlier: "low" }, ["c"], [], "low"],
    ["a row that gave way below one that stays", [{ id: "0" }], { events: [{ id: "a" }, { id: "c" }], earlier: "low" },
      ["a", "c"], ["0"], "top"],
    ["rows that left at the top", [{ id: "0" }], { events: [{ id: "c" }], earlier: "low" }, ["c"], ["0", "a", "b"], "top"],
  ]) {
    const state = { draft: "", events: [], pending: [], resolved: new Set() };
    vm.runInNewContext(declarations(["STALL_MS", "STALE_DRAFT", "writeRoom", "suspendConnection", "connectSession"])
      + "\nconnectSession();", { ...kindEnv, active: { id: "codex", kind: "session" }, states: new Map([["codex", state]]) });
    const say = change => opened.at(-1).listeners.snapshot({ data: JSON.stringify({ status: "Connected", send: true,
      generation: "g1", ...change }) });
    say({ events: shownRows, earlier: "top" });
    state.older = older;
    say(next);
    assert.deepEqual([ids(state.events), ids(state.older), state.earlier], [rows, above, cursor], name);
  }
  console.log("A read that found nothing yet leaves the conversation on the page.");
}

// Resume with overlapping rows or a replacement window, then read as far back as the start.
(async () => {
  const rows = ids => ids.map(id => ({ id, kind: "message", role: "user", text: String(id) }));
  for (const [name, loadedCursor, pending, live, cursor, resumed, pages, complete] of [
    ["overlap", 3, false, [4, 5, 6], 4, [3, 4, 5, 6], [[3, [1, 2], null]], [1, 2, 3, 4, 5, 6]],
    ["gap after reaching the start", null, false, [8, 9], 8, [8, 9],
      [[8, [5, 6, 7], 5], [5, [1, 2, 3, 4], null]], [1, 2, 3, 4, 5, 6, 7, 8, 9]],
    ["gap with a request pending", 3, true, [8, 9], 8, [8, 9],
      [[8, [5, 6, 7], 5], [5, [1, 2, 3, 4], null]], [1, 2, 3, 4, 5, 6, 7, 8, 9]],
    ["complete replacement", null, false, [8, 9], null, [8, 9], [], [8, 9]],
  ]) {
    const state = { draft: "", events: [], pending: [], resolved: new Set() };
    const requests = [];
    let displayed;
    const env = {
      ...kindEnv, active: { id: "codex", kind: "session" }, states: new Map([["codex", state]]),
      URLSearchParams, conversationHistory: { scrollHeight: 100, scrollTop: 0 },
      reconcileOutbox() {}, renderSessionStatus() {},
      setNotice(text) { assert.fail(text); },
      renderEvents(view) {
        displayed = Array.from([...(view.older ?? []), ...view.events], item => item.id);
      },
      request(url) { return new Promise(resolve => requests.push({ url, resolve })); },
    };
    vm.runInNewContext(declarations(["STALL_MS", "STALE_DRAFT", "writeRoom", "suspendConnection", "connectSession",
      "loadEarlier"]) + "\nconnectSession();", env);
    const snapshot = (events, earlier) => opened.at(-1).listeners.snapshot({ data: JSON.stringify({
      status: "Connected", generation: "g1", events: rows(events), earlier,
    }) });
    const answer = async (loading, before, events, earlier) => {
      const request = requests.shift();
      assert.equal(request?.url, `/api/history?session=codex&generation=g1&before=${before}`, name);
      request.resolve({ events: rows(events), earlier });
      await loading;
    };

    const reachedStart = loadedCursor === null;
    snapshot([4, 5], 4);
    await answer(env.loadEarlier(state), 4, reachedStart ? [1, 2, 3] : [3], loadedCursor);
    const outstanding = pending ? env.loadEarlier(state) : null;
    const stale = pending ? requests.shift() : null;

    env.suspendConnection();
    env.connectSession();
    snapshot(live, cursor);
    assert.deepEqual(displayed, resumed, name);

    for (const [before, events, earlier] of pages) {
      const loading = env.loadEarlier(state);
      if (stale && before === cursor) {
        assert.equal(stale.url, "/api/history?session=codex&generation=g1&before=3", name);
        stale.resolve({ events: rows([1, 2]), earlier: null });
        await outstanding;
        assert.deepEqual(displayed, resumed, name);
        const duplicate = env.loadEarlier(state);
        assert.equal(requests.length, 1, name);
        await duplicate;
      }
      await answer(loading, before, events, earlier);
    }
    assert.deepEqual(displayed, complete, name);
    const atStart = env.loadEarlier(state);
    assert.equal(requests.length, 0, name);
    await atStart;
  }
  console.log("Resuming a chat keeps its history contiguous.");
})().catch(error => { console.error(error); process.exitCode = 1; });

// What stands above the oldest message after a page of history: the button, the line about older messages, or nothing.
(async () => {
  for (const [name, page, button, line] of [
    ["a page that ends at the seven days", { earlier: null, week: true }, false, true],
    ["a page that ends at the start", { earlier: null, week: false }, false, false],
    ["a page with a cursor", { earlier: 2, week: false }, true, false],
  ]) for (const view of ["live", "window", "opened"]) {
    const list = {
      dataset: {}, children: [], querySelectorAll: () => [],
      querySelector: selector => list.children.find(node => `${node.className}`.split(" ").includes(selector.slice(1))) ?? null,
      append(...nodes) { list.children.push(...nodes); },
      prepend(...nodes) { list.children.unshift(...nodes); },
      replaceChildren(...nodes) { list.children = nodes; },
    };
    const textElement = (tag, text, className) => ({ className, addEventListener() {},
      remove() { list.children = list.children.filter(node => node !== this); } });
    const env = {
      active: { id: "codex" }, events: list, textElement, document: {}, URLSearchParams, sendAgain() {},
      conversationHistory: { scrollHeight: 100, scrollTop: 0, clientHeight: 100 },
      rowsInOrder: rows => rows, eventRows: rows => rows.map(() => textElement("article", "", "message")),
      didNotArrive: () => false, isStep: () => false, hasPeerResultChanges: () => false, shownChips: () => new Map(),
      helperCount: () => 0, reconcileOutbox() {}, renderSessionStatus() {}, setNotice: text => assert.fail(text),
      request: async () => ({ events: [{ id: 3 }], ...page }),
    };
    vm.runInNewContext(`let displayedActivity = null;\n${declarations(["renderEvents", "sameTranscriptEvent", "loadEarlier"])}`, env);
    const state = { generation: "g1", events: [{ id: 4 }], earlier: 4 };
    if (view !== "live") state.found = { events: [{ id: 4 }], ...(view === "opened" ? page : { earlier: 4 }) };
    if (view === "opened") env.renderEvents(state);
    else await env.loadEarlier(state);
    const shown = selector => list.querySelector(selector) !== null;
    assert.deepEqual([shown(".load-earlier"), shown(".week-end")], [button, line], `${name}, ${view}`);
  }
})().catch(error => { console.error(error); process.exitCode = 1; });

// A touch in another tab ends the old cookie a moment before the browser has the new one: a 401 is asked again.
(async () => {
  for (const [refusals, signIns] of [[1, 0], [2, 1]]) {
    let asked = 0;
    let shown = 0;
    let lost;
    roomState.recoveredDrafts = chatState.recoveredDrafts = [];
    const env = { ...kindEnv };
    env.request = async () => {
      if ((asked += 1) <= refusals) throw Object.assign(new Error("refused"), { status: 401 });
    };
    env.accessRequired = () => { shown += 1; };
    env.setTimeout = (callback, delay) => { if (delay === 1000) lost = callback; return 1; };
    vm.runInNewContext(declarations(["STALL_MS", "STALE_DRAFT", "writeRoom", "suspendConnection", "connectSession"])
      + "\nconnectSession();", env);
    opened.at(-1).listeners.error();
    await new Promise(setImmediate);
    assert.deepEqual([asked, shown], [1, 0], "nothing is shown at the first refusal");
    lost();
    await new Promise(setImmediate);
    assert.deepEqual([asked, shown], [2, signIns]);
  }
  console.log("A refused stream asks once more before the sign-in shows.");
})().catch(error => { console.error(error); process.exitCode = 1; });

// An approval with Approve and Deny, on plain objects in place of the page. `press` presses Approve.
function openApproval() {
  const makeNode = tag => ({
    tag, dataset: {}, children: [], className: "", textContent: "",
    append(...nodes) { for (const node of nodes) { node.parent = this; this.children.push(node); } },
    remove() { this.parent.children = this.parent.children.filter(node => node !== this); },
    addEventListener(name, fn) { this[name] = fn; },
    all() { return this.children.flatMap(node => [node, ...node.all()]); },
    querySelector(selector) { return this.all().find(node => `.${node.className}` === selector); },
    querySelectorAll(tagName) { return this.all().filter(node => node.tag === tagName); },
  });
  const session = { id: "codex", approvals: true };
  const state = { connection: "connected", pending: [], deciding: new Set(), resolved: new Set(), feedback: null,
    draft: "Half a message", recoveredDrafts: ["An older one"] };
  const page = { state, sent: 0, signIns: [], approvals: makeNode("div") };
  const env = {
    approvals: page.approvals, conversationHistory: {}, document: { createElement: makeNode },
    performance: { now: () => 0 },
    textElement: (tag, text, className = "") => Object.assign(makeNode(tag), { textContent: text, className }),
    followSessions: set => set(session, new Map([["codex", state]])),
    upcalls: () => ({
      accessRequired: (text, drafts) => page.signIns.push(drafts), renderSessions() {},
      renderFooter: () => env.renderApprovals(session, state),
    }),
    setTimeout(callback) { page.late = callback; return 1; },
    clearTimeout() {},
    request: () => new Promise((resolve, reject) => {
      page.sent += 1;
      page.answer = { resolve, reject };
    }),
  };
  vm.runInNewContext([declarations(["answered"]), moduleScript("approvals/questions.js"),
    moduleScript("approvals/ui-approvals.js")].join("\n"), env);
  page.buttons = () => page.approvals.querySelectorAll("button").map(button => button.disabled);
  // Long after the card came: a press that is too early is for test_approval_press.js.
  page.press = () => page.approvals.querySelectorAll("button")[0].click({ timeStamp: 60000 });
  // The server still lists the approval, as core/stream.js reads it.
  page.snapshot = () => {
    state.pending = [{ id: "one", summary: "Run a command" }].filter(item => !state.resolved.has(item.id));
    env.renderApprovals(session, state);
  };
  page.snapshot();
  return page;
}

(async () => {
  const refusal = status => page => page.answer.reject({ status });
  const [gone, gray, ready] = [[], [true, true], [false, false]];
  // The buttons after the answer, and after a later snapshot that still lists the approval.
  for (const [name, answer, atOnce, later] of [
    ["confirmed", page => page.answer.resolve({ ok: true }), gone, gone],
    ...[404, 409, 410].map(status => [status, refusal(status), gone, ready]),
    ...[403, 500, 503].map(status => [status, refusal(status), gray, ready]),
    ["the connection drops", page => page.answer.reject(new TypeError("Failed to fetch")), gray, ready],
    ["no answer in time", page => page.late?.(), gray, ready],
  ]) {
    const page = openApproval();
    page.press();
    page.press();
    assert.deepEqual(page.buttons(), gray, `${name}: the request is open`);
    answer(page);
    await new Promise(setImmediate);
    assert.deepEqual(page.buttons(), atOnce, `${name}: after the answer`);
    assert.equal(page.state.feedback?.error, atOnce === gray, `${name}: the line`);
    if (atOnce === gray) page.press();
    assert.equal(page.sent, 1, `${name}: one request`);
    page.snapshot();
    assert.deepEqual(page.buttons(), later, `${name}: after the next snapshot`);
  }
  const refused = openApproval();
  refused.press();
  refusal(401)(refused);
  await new Promise(setImmediate);
  // The caller hands over no list: the sign-in screen collects the texts itself (tests/test_draft_reload.js).
  assert.deepEqual(refused.signIns, [undefined], "the sign-in shows once, and not as a sign-out");
  assert.deepEqual([refused.state.draft, refused.state.recoveredDrafts], ["Half a message", ["An older one"]]);
  console.log("Only a confirmed decision hides an approval, and a refused one leads to the sign-in.");
})().catch(error => { console.error(error); process.exitCode = 1; });
