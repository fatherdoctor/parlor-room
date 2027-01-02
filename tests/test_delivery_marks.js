// The mark on the bubble of each message sent in this page: "Sent", "Received", "Not sent" or "Not sure". The test runs the
// page's own send, stream and row code on a small DOM.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const { css, declarations, moduleScript, web } = require("./web_source.js");
const read = name => fs.readFileSync(path.join(web, name), "utf8");
const settled = () => new Promise(resolve => setImmediate(resolve));
const UNSURE = "Not sure it arrived. Check options";

// Enough of a DOM for lib/markdown.js and for a first draw by the vendored Preact.
class Node {
  constructor(tag) {
    Object.assign(this, { tag, className: "", children: [], dataset: {}, parentNode: null });
  }
  set textContent(text) { this.children = [String(text)]; }
  get textContent() { return this.children.map(child => typeof child === "string" ? child : child.textContent).join(""); }
  get childNodes() { return this.children; }
  get firstChild() { return this.children[0] ?? null; }
  get nextSibling() { return this.parentNode?.children[this.parentNode.children.indexOf(this) + 1] ?? null; }
  append(...items) {
    for (const item of items) {
      if (typeof item !== "string") item.parentNode = this;
      this.children.push(item);
    }
  }
  appendChild(item) { this.append(item); return item; }
  insertBefore(item, next) {
    item.parentNode = this;
    this.children.splice(next ? this.children.indexOf(next) : this.children.length, 0, item);
    return item;
  }
  replaceChildren(...items) { this.children = []; this.append(...items); }
  get lastElementChild() { return this.children.at(-1) ?? null; }
  get classList() { return { contains: name => this.className.split(" ").includes(name) }; }
  remove() { this.parentNode.children.splice(this.parentNode.children.indexOf(this), 1); }
  querySelectorAll() { return []; }
  querySelector() { return null; }
  removeAttribute(key) { delete this[key]; }
  setAttribute(key, value) {
    if (key === "class") this.className = value;
    else if (key.startsWith("data-")) this.dataset[key.slice(5).replace(/-(.)/g, (_, letter) => letter.toUpperCase())] = value;
    else this[key] = value;
  }
  addEventListener() {}
}

const classes = node => (node.className ?? "").split(" ");
const nodesIn = node => node.children.filter(child => typeof child !== "string").flatMap(child => [child, ...nodesIn(child)]);
const withClass = (node, name) => nodesIn(node).filter(child => classes(child).includes(name));

// `storage` is the one of the tab, which a reload keeps.
function openPage(storage = new Map()) {
  const notice = { text: "" };
  const requests = [];
  let lastId = null;
  const streams = [];
  const env = vm.createContext({
    console, crypto,
    document: {
      hidden: false, activeElement: null,
      createElement: tag => new Node(tag),
      createTextNode: text => { const node = new Node("#text"); node.textContent = text; return node; },
    },
    events: new Node("section"),
    conversationHistory: { scrollHeight: 100, scrollTop: 0, clientHeight: 100 },
    message: { value: "", selectionStart: 0, selectionEnd: 0, focus() {} },
    active: { id: "example", label: "Example", send: true },
    states: new Map(), source: null, displayedActivity: null,
    EventSource: class {
      constructor() { this.listeners = {}; streams.push(this); }
      addEventListener(type, listener) { this.listeners[type] = listener; }
      close() {}
    },
    setTimeout: () => 0, clearTimeout() {},
    textElement(tag, text, className = "") {
      const node = new Node(tag);
      node.textContent = text;
      node.className = className;
      return node;
    },
    element: () => ({}),
    setNotice(text) { notice.text = text; },
    browserSession: () => ({ getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value),
      removeItem: key => storage.delete(key) }),
    accessRequired() {},
    renderSessions() {}, renderSessionStatus() {}, renderApprovals() {}, renderTurnControls() {}, renderContextChips() {},
    renderActivity() {}, showDraftRecovery() {}, syncComposer() {}, writeRoom() {},
    request(url, body) {
      return new Promise((resolve, reject) => requests.push({ url, body, resolve, reject }));
    },
  });
  // The vendored module as a script: its exports become globals of the context, as the imports are in the page.
  vm.runInContext(`(() => {${read("vendor/preact-htm.js").replace(/export\s*\{([^}]*)\};?\s*$/,
    (_, names) => `Object.assign(globalThis, {${names.replace(/(\w+) as (\w+)/g, "$2: $1")}});`)}})();`, env);
  vm.runInContext("const showToolSteps = false;", env);
  for (const name of ["lib/markdown.js", "messages/transcript-view.js", "messages/activity.js", "messages/receipt.js", "messages/bubble.js", "messages/row.js", "messages/rows.js"]) {
    vm.runInContext(read(name).replace(/^import .*;$/gm, "").replaceAll("export ", ""), env);
  }
  vm.runInContext(moduleScript("messages/ui-outbox.js") + declarations([
    "renderEvents", "sameTranscriptEvent", "STALE_DRAFT", "STALE_DRAFT_KEPT", "sendBlockReason", "hasPermissionPrompt",
    "renderFooter", "takeUnreadBack", "answered", "SEND_ANSWER_MS", "keepStaleDraft", "sendMessage", "showOwnMessage", "mayTakeNext", "emptyOutbox", "put", "sendAgain", "STALL_MS", "connectSession", "newSessionState",
  ]), env);
  const state = env.newSessionState("example");
  env.states.set("example", state);
  env.connectSession();

  let last = { status: "Connected", send: true, generation: "gen-1", events: [], pending: [], delivery: null };
  return {
    env, state, notice,
    // The server sends whole snapshots; a test names only what changed.
    snapshot(change = {}) {
      // The word of the server is about the newest message, if the test does not say so.
      last = { ...last, ...(change.delivery ? { delivery_id: lastId } : {}), ...change };
      streams.at(-1).listeners.snapshot({ data: JSON.stringify(last) });
    },
    heartbeat: () => streams.at(-1).listeners.heartbeat(),
    press(text) {
      env.message.value = state.draft = text;
      state.draftGeneration = state.generation;
      env.sendMessage();
    },
    async answer(value) {
      const request = requests.shift();
      assert.equal(request?.url, "/api/send");
      lastId = request.body.id;
      if (value?.status) request.reject(value);
      else request.resolve(value);
      await settled();
    },
    async send(text, value = { ok: true, delivery: "pending" }) {
      state.answerPending = false; // As after the next snapshot.
      this.press(text);
      await this.answer(value);
    },
    waits: () => requests.length,
    // The line below each message that did not arrive.
    lines: () => env.events.children.flatMap(row => withClass(row, "again").map(node => node.textContent)),
    // Every row in its order: the text of a message, or the finished words of a line of steps.
    layout: () => env.events.children.map(row => row.dataset.rawText ?? withClass(row, "activity-done")[0].textContent),
    // Each message on the page with the word of its mark, or null when it has none.
    marks() {
      return env.events.children.filter(row => classes(row).includes("message")).map(row => {
        const receipts = withClass(row, "receipt");
        assert.ok(receipts.length <= 1, "a message has one mark at most");
        return [row.dataset.rawText, receipts[0]?.dataset.word ?? null];
      });
    },
  };
}

const said = (id, text) => ({ id, role: "user", kind: "message", text, timestamp: Math.floor(Date.now() / 1000) });
const reply = (id, text) => ({ ...said(id, text), role: "assistant" });

async function test() {
  {
    // Open at the press, filled when the agent has it. The copy and the transcript entry never both show, and no line
    // says it too.
    const page = openPage();
    const old = said("u0", "Hello");
    page.snapshot({ events: [old] });
    assert.deepEqual(page.marks(), [["Hello", null]], "a message from before this page has no mark");
    page.press("Hello");
    assert.deepEqual(page.marks(), [["Hello", null], ["Hello", "Sent"]], "before the server answers");
    await page.answer({ ok: true, delivery: "pending" });
    page.snapshot({ delivery: "pending" });
    assert.deepEqual(page.marks(), [["Hello", null], ["Hello", "Sent"]]);
    page.snapshot({ delivery: "confirmed" });
    assert.deepEqual(page.marks(), [["Hello", null], ["Hello", "Received"]], "the gate saw it before the events have it");
    page.snapshot({ events: [old, said("u1", "Hello")] });
    assert.deepEqual(page.marks(), [["Hello", null], ["Hello", "Received"]]);
    page.snapshot({ events: [old, said("u1", "Hello"), reply("a1", "Hi")] });
    assert.deepEqual(page.marks(), [["Hello", null], ["Hello", "Received"], ["Hi", null]]);
    await page.send("At once", { ok: true, delivery: "confirmed" });
    assert.deepEqual(page.marks().at(-1), ["At once", "Received"]);
    assert.deepEqual([page.notice.text, page.lines()], ["", []]);

    // The mark stands directly after the text, so a screen reader says it there. The time has no part in it.
    const marked = page.env.events.children[1];
    assert.deepEqual(marked.children.map(child => child.className), ["body", "receipt"]);
    assert.deepEqual(marked.children[0].children.map(child => child.className), ["copy markdown", "stamp"]);
  }
  {
    // The gate could not confirm it. The text comes late, while the server still says "unconfirmed".
    const page = openPage();
    page.snapshot();
    await page.send("Late");
    page.snapshot({ delivery: "unconfirmed", delivery_id: "ab".repeat(16) });
    page.snapshot({ delivery: "confirmed", delivery_id: "ab".repeat(16) });
    page.snapshot({ delivery: "confirmed", delivery_id: null });
    assert.deepEqual(page.marks(), [["Late", "Sent"]], "a word about the message of another device");
    page.snapshot({ delivery: "pending" });
    page.snapshot({ delivery: "unconfirmed" });
    assert.deepEqual(page.marks(), [["Late", "Not sure"]]);
    assert.deepEqual([page.notice.text, page.lines()], ["", [UNSURE]], "one line, at the message");
    page.snapshot({ delivery: null });
    assert.deepEqual(page.marks(), [["Late", "Not sure"]], "the mark outlives the server's warning");
    page.snapshot({ delivery: "unconfirmed", events: [said("u1", "Late")] });
    assert.deepEqual(page.marks(), [["Late", "Received"]]);
    assert.deepEqual(page.lines(), []);
    page.snapshot({ delivery: "unconfirmed" });
    await page.send("Next");
    assert.deepEqual(page.marks(), [["Late", "Received"], ["Next", "Sent"]], "the word on the message before does not reach it");
  }
  {
    // Refused, and lost. The text stays in its row, and nothing goes out again by itself.
    const page = openPage();
    page.snapshot();
    await page.send("Refused", { status: 409 });
    await page.send("Lost", { status: 503 });
    const mark = page.state.outbox[1].mark;
    assert.deepEqual(page.marks(), [["Refused", "Not sent"], ["Lost", "Not sure"]]);
    assert.deepEqual(page.lines(), ["Not sent. Check options", UNSURE]);
    assert.equal(page.env.message.value, "");
    assert.equal(page.notice.text, "");
    page.snapshot({ events: [said("u1", "Refused"), said("u2", "Lost")], sent_as: { u2: mark } });
    assert.deepEqual(page.marks(), [["Refused", "Not sent"], ["Refused", null], ["Lost", "Received"]],
      "a refused message never left, so an equal text is another one");
    assert.equal(page.waits(), 0);
  }
  {
    // Messages that failed keep their place and their order when the chat goes on, also after a reload.
    const storage = new Map();
    const page = openPage(storage);
    const before = said("u0", "Before");
    page.snapshot({ events: [before] });
    await page.send("Refused", { status: 409 });
    await page.send("Lost", { status: 503 });
    const events = [before, reply("a1", "One"), said("u1", "Two"), reply("a2", "Three")];
    page.snapshot({ events: events.slice(0, 2) });
    page.snapshot({ events });
    const order = ["Before", "Refused", "Lost", "One", "Two", "Three"];
    assert.deepEqual(page.layout(), order);
    const reloaded = openPage(storage);
    reloaded.snapshot({ events });
    assert.deepEqual(reloaded.layout(), order);

    // The entry before them is not loaded, so the times say where they stand.
    const now = Math.floor(Date.now() / 1000);
    const timed = [{ ...reply("a0", "Old"), timestamp: now - 600 }, { ...reply("a3", "New"), timestamp: now + 600 }];
    page.snapshot({ events: timed });
    assert.deepEqual(page.layout(), ["Old", "Refused", "Lost", "New"]);

    // A saved outbox from an earlier page, without the `after` key (or even `at`), still loads cleanly.
    const saved = "parlor-room:outbox:example";
    const legacy = JSON.parse(storage.get(saved)).map(({ after, ...rest }) => rest);
    legacy.push({ text: "Queued before", mark: "cd".repeat(16), generation: "gen-1", delivery: "sent", stage: "queued",
      line: "", before: ["u0"] });
    const legacyStorage = new Map([[saved, JSON.stringify(legacy)]]);
    const fromLegacy = openPage(legacyStorage);
    // The entry "u0" says that it is still the same conversation.
    fromLegacy.snapshot({ events: [timed[0], { ...before, timestamp: now - 300 }, timed[1]] });
    assert.deepEqual(fromLegacy.marks(), [
      ["Old", null], ["Before", null], ["Refused", "Not sent"], ["Lost", "Not sure"], ["New", null], ["Queued before", "Not sent"],
    ]);
  }
  {
    // A message that failed inside a turn does not take the diff away from the last reply of that turn.
    const page = openPage();
    const call = { role: "system", kind: "tool", call_id: "c1" };
    const events = [{ ...said("u0", "Change it"), turn_boundary: true }];
    page.snapshot({ events });
    await page.send("Refused", { status: 409 });
    events.push({ ...said("s1", "Input"), ...call, summary: "Edit" },
      { ...said("s2", "Output"), ...call, summary: "Tool result", tool_result: true, changes: [{ path: "a.js", added: 2, removed: 1 }] },
      reply("a1", "Done"));
    page.snapshot({ events });
    const turn = ["Change it", "Refused", "Ran 1 tool", "Done"];
    assert.deepEqual(page.layout(), [...turn, "Diff +2 −1"]);
    events.push(reply("a2", "One more word"));
    page.snapshot({ events });
    assert.deepEqual(page.layout(), [...turn, "One more word", "Diff +2 −1"]);
    page.press("Next");
    assert.deepEqual(page.layout(), [...turn, "One more word", "Diff +2 −1", "Next"], "a message on its way ends no turn");
  }
  {
    // A message fails between the steps of the agent: it cuts their line in two, and new steps join the last one.
    const page = openPage();
    const step = id => ({ ...said(id, "Output"), role: "system", kind: "tool", summary: "Read", call_id: id });
    const events = [said("u0", "Look"), step("s1"), step("s2")];
    page.snapshot({ events });
    page.press("Wait");
    events.push(step("s3"));
    page.snapshot({ events });
    assert.deepEqual(page.layout(), ["Look", "Ran 3 tools", "Wait"], "on its way it stands at the end");
    await page.answer({ status: 409 });
    assert.deepEqual(page.layout(), ["Look", "Ran 2 tools", "Wait", "Ran 1 tool"]);
    events.push(step("s4"));
    page.snapshot({ events });
    assert.deepEqual(page.layout(), ["Look", "Ran 2 tools", "Wait", "Ran 2 tools"]);
    events.push(reply("a1", "Done"));
    page.snapshot({ events });
    assert.deepEqual(page.layout(), ["Look", "Ran 2 tools", "Wait", "Ran 2 tools", "Done"]);
  }
  {
    // Sent again, a failed message (not sent or not sure) is a new one at the end and its old row goes.
    // An uncertain one whose entry comes late is that entry.
    const page = openPage();
    const events = [said("u0", "Before")];
    page.snapshot({ events });
    await page.send("Refused", { status: 409 });
    await page.send("Maybe", { status: 503 });
    await page.send("Lost", { status: 503 });
    const lostMark = page.state.outbox[2].mark;
    events.push(reply("a1", "One"));
    page.snapshot({ events });
    page.env.sendAgain(page.state, page.state.outbox[0]);
    await page.answer({ ok: true, delivery: "confirmed" });
    page.env.sendAgain(page.state, page.state.outbox[0]);
    await page.answer({ ok: true, delivery: "confirmed" });
    assert.deepEqual(page.marks(), [
      ["Before", null], ["Lost", "Not sure"], ["One", null], ["Refused", "Received"], ["Maybe", "Received"],
    ]);
    events.push(said("u1", "Lost"));
    page.snapshot({ events, sent_as: { u1: lostMark } });
    assert.deepEqual(page.marks(), [
      ["Before", null], ["One", null], ["Lost", "Received"], ["Refused", "Received"], ["Maybe", "Received"],
    ]);
  }
  {
    // Messages queued behind a turn stay "Sent" until each arrives; one entry can bring several.
    const page = openPage();
    page.snapshot({ status: "Working", controls: { active: true } });
    for (const text of ["One", "Two", "Three"]) {
      await page.send(text);
      page.snapshot({ delivery: "pending" });
    }
    page.snapshot({ events: [reply("a1", "Busy")] });
    assert.deepEqual(page.marks(), [["Busy", null], ["One", "Sent"], ["Two", "Sent"], ["Three", "Sent"]]);
    page.snapshot({ events: [reply("a1", "Busy"), said("u1", "One")] });
    assert.deepEqual(page.marks(), [["Busy", null], ["One", "Received"], ["Two", "Sent"], ["Three", "Sent"]]);
    page.snapshot({ events: [reply("a1", "Busy"), said("u1", "One"), said("u2", "Two\nThree")] });
    assert.deepEqual(page.marks(), [["Busy", null], ["One", "Received"], ["Two\nThree", "Received"]]);
  }
  {
    // A session that takes one message at a time: the second one waits in the conversation, and nothing refuses it.
    const page = openPage();
    page.snapshot();
    await page.send("One");
    page.press("Two");
    assert.equal(page.waits(), 0, "the snapshot after the answer says whether it may go");
    page.snapshot({ delivery: "pending", send: false });
    page.press("Three");
    assert.equal(page.waits(), 0);
    assert.deepEqual(page.marks(), [["One", "Sent"], ["Two", "Sent"], ["Three", "Sent"]]);
    page.snapshot({ delivery: "confirmed", send: true });
    assert.equal(page.waits(), 1);
    await page.answer({ ok: true, delivery: "confirmed" });
    await page.answer({ ok: true, delivery: "confirmed" });
    assert.deepEqual(page.marks(), [["One", "Received"], ["Two", "Received"], ["Three", "Received"]]);
  }
  {
    // The stream says nothing new after the answer: a heartbeat frees the next message.
    const page = openPage();
    page.snapshot();
    await page.send("One");
    page.press("Two");
    assert.equal(page.waits(), 0);
    page.heartbeat();
    assert.equal(page.waits(), 1);
  }
  // A message that arrives late stands above the one that was sent after it and failed, also after a reload.
  for (const [match, arrived] of [["text", "A"], ["sent_as", "Recorded A"]]) {
    const storage = new Map();
    const page = openPage(storage);
    const before = said("u0", "Before");
    page.snapshot({ events: [before] });
    await page.send("C", { status: 409 });
    await page.send("A");
    page.snapshot({ delivery: "unconfirmed" });
    const mark = page.state.outbox.at(-1).mark;
    await page.send("B", { status: 409 });
    assert.deepEqual(page.marks(), [["Before", null], ["C", "Not sent"], ["A", "Not sure"], ["B", "Not sent"]], match);

    const events = [before, said("u1", arrived), reply("a1", "Answer")];
    const sent_as = match === "sent_as" ? { u1: mark } : {};
    const order = ["Before", "C", arrived, "B", "Answer"];
    page.snapshot({ events, sent_as, delivery: null });
    assert.deepEqual(page.layout(), order, match);
    assert.deepEqual(page.marks(), [["Before", null], ["C", "Not sent"], [arrived, "Received"], ["B", "Not sent"], ["Answer", null]], match);
    const reloaded = openPage(storage);
    reloaded.snapshot({ events, sent_as });
    assert.deepEqual(reloaded.layout(), order, `${match} after a reload`);
    assert.deepEqual(reloaded.marks(), [["Before", null], ["C", "Not sent"], [arrived, null], ["B", "Not sent"], ["Answer", null]], `${match} after a reload`);
  }
  {
    // The answer was lost, and the server knows better.
    const page = openPage();
    page.snapshot();
    await page.send("Lost answer", { status: 503 });
    assert.deepEqual(page.marks(), [["Lost answer", "Not sure"]]);
    page.snapshot({ delivery: "confirmed" });
    assert.deepEqual(page.marks(), [["Lost answer", "Received"]]);
  }
  {
    // The same words from another device cannot confirm a send whose answer was lost.
    const page = openPage();
    page.snapshot();
    await page.send("Yes", { status: 503 });
    const mark = page.state.outbox[0].mark;
    const seconds = Math.floor(Date.now() / 1000);
    page.snapshot({ events: [{ ...said("u1", "Yes"), timestamp: seconds + 3600 }] });
    assert.deepEqual(page.marks(), [["Yes", "Not sure"], ["Yes", null]]);
    page.snapshot({ events: [{ ...said("u1", "Yes"), timestamp: seconds + 3600 }, { ...said("u2", "Yes"), timestamp: seconds + 30 }] });
    assert.deepEqual(page.marks(), [["Yes", "Not sure"], ["Yes", null], ["Yes", null]]);
    page.snapshot({ sent_as: { u2: mark } });
    assert.deepEqual(page.marks(), [["Yes", null], ["Yes", "Received"]]);
  }
  {
    // Out of the queue and never read: the filled circle was too early. The row goes, and its text is in the box again.
    const page = openPage();
    page.snapshot();
    await page.send("Waits", { ok: true, delivery: "confirmed" });
    const waits = page.state.outbox[0].mark;
    page.snapshot({ delivery: "confirmed" });
    assert.deepEqual(page.marks(), [["Waits", "Received"]]);
    page.snapshot({ delivery: "confirmed", taken_back: [waits] });
    assert.deepEqual([page.marks(), page.lines()], [[], []]);
    assert.deepEqual([page.env.message.value, page.state.draft], ["Waits", "Waits"]);
    assert.match(page.notice.text, /^Nobody read it\./);
    page.snapshot({ delivery: "confirmed", taken_back: [waits], status: "Working" });
    assert.deepEqual(page.marks(), [], "the word of the gate does not bring the row back");
    assert.equal(page.env.message.value, "Waits", "the text comes back once");
    assert.equal(page.waits(), 0, "nothing is sent again by itself");
  }
  {
    // The server names the message that an entry shows. Equal words of another device a moment later are not this one.
    const page = openPage();
    page.snapshot();
    await page.send("Yes", { status: 503 });
    const mark = page.state.outbox[0].mark;
    page.snapshot({ events: [said("u1", "Yes")], sent_as: { u1: "ab".repeat(16) } });
    page.snapshot({ events: [said("u1", "Yes")], sent_as: undefined });
    assert.deepEqual(page.marks(), [["Yes", "Not sure"], ["Yes", null]]);
    page.snapshot({ events: [said("u1", "Yes"), said("u2", "Other words")], sent_as: { u2: mark } });
    assert.deepEqual(page.marks(), [["Yes", null], ["Other words", "Received"]]);
  }
  {
    // A send without its answer is matched by its ID only, never by its text; matching by text comes after the
    // answer. An entry with the same text is another device's while the answer has not come back.
    for (const [name, answerFirst, named, gone] of [
      ["an equal text before the answer is another device's", false, false, false],
      ["the ID matches the send before its answer", false, true, true],
      ["an equal text after the answer is the message", true, false, true],
    ]) {
      const page = openPage();
      page.snapshot();
      page.press("Same words");
      const mark = page.state.outbox[0].mark;
      assert.equal(page.state.outbox[0].stage, "asked", name);
      if (answerFirst) await page.answer({ ok: true, delivery: "pending" });
      page.snapshot({ events: [said("u1", "Same words")], ...(named ? { sent_as: { u1: mark } } : {}) });
      assert.equal(page.state.outbox.length, gone ? 0 : 1, name);
      assert.deepEqual(page.marks(), gone ? [["Same words", "Received"]]
        : [["Same words", null], ["Same words", "Sent"]], name);
    }
  }
  {
    // The transcript can be faster than the answer: an entry with the same text that came while the message had no
    // answer is not its own then, and the answer that settles takes it, without waiting for the next snapshot.
    const page = openPage();
    page.snapshot();
    page.press("Race");
    page.snapshot({ events: [said("u1", "Race")] });
    assert.equal(page.state.outbox.length, 1, "while the answer has not come back, the row stays");
    await page.answer({ ok: true, delivery: "pending" });
    assert.equal(page.state.outbox.length, 0, "the answer settles, and the entry takes the row at once");
    assert.deepEqual(page.marks(), [["Race", "Received"]], "one row, the entry of the transcript");
  }
  {
    // A sign-out while the request runs: the late answer writes no text back into the storage of the tab.
    const storage = new Map();
    const page = openPage(storage);
    page.snapshot();
    page.press("Race");
    page.press("Waits behind it");
    page.snapshot({ events: [said("u1", "Race")] });
    page.env.states.clear();
    storage.clear();
    await page.answer({ ok: true, delivery: "pending" });
    assert.deepEqual([...storage.keys()], [], "the storage stays empty after a sign-out");
  }
  {
    // A message that itself holds the marks of a paste: the server shows it without them.
    const page = openPage();
    page.snapshot();
    await page.send('See <pasted_content id="x">\none\n</pasted_content id="x">');
    page.snapshot({ events: [said("u1", "See one")] });
    assert.deepEqual(page.marks(), [["See one", "Received"]]);
  }
  {
    // Two messages with the same text: each has its own mark.
    const page = openPage();
    page.snapshot();
    await page.send("Repeat", { status: 503 });
    await page.send("Repeat");
    assert.deepEqual(page.marks(), [["Repeat", "Not sure"], ["Repeat", "Sent"]]);
    page.snapshot({ events: [said("u1", "Repeat")] });
    assert.deepEqual(page.marks(), [["Repeat", "Not sure"], ["Repeat", "Received"]]);
    page.snapshot({ events: [said("u1", "Repeat"), said("u2", "Repeat")] });
    assert.deepEqual(page.marks(), [["Repeat", "Not sure"], ["Repeat", "Received"], ["Repeat", null]]);
  }
  {
    // A reconnect, with the same generation or a new one, changes no mark.
    const page = openPage();
    const before = [said("u0", "Before"), said("u1", "First")];
    page.snapshot({ events: [before[0]] });
    await page.send("First");
    page.snapshot({ events: before });
    await page.send("Second", { status: 503 });
    await page.send("Third");
    page.snapshot({ delivery: "pending" });
    const marks = [["Before", null], ["First", "Received"], ["Second", "Not sure"], ["Third", "Sent"]];
    assert.deepEqual(page.marks(), marks);
    page.env.connectSession();
    page.snapshot();
    assert.deepEqual(page.marks(), marks);
    page.snapshot({ generation: "gen-2" });
    assert.deepEqual(page.marks(), marks);
    page.snapshot({ generation: null, send: false, events: [] });
    page.snapshot({ generation: "gen-3", send: true, events: before });
    assert.deepEqual(page.marks(), marks);
    page.snapshot({ delivery: "confirmed", events: [...before, said("u3", "Third")] });
    assert.deepEqual(page.marks(), [...marks.slice(0, 3), ["Third", "Received"]]);
    // Another conversation shows none of them, and the text that did not arrive is kept as an earlier draft.
    page.snapshot({ generation: "gen-4", delivery: null, events: [said("n1", "Second")] });
    assert.deepEqual(page.marks(), [["Second", null]]);
    assert.deepEqual([...page.state.recoveredDrafts], ["Second"]);
  }
  {
    // A reload in the middle: no text is lost, nothing is sent again, and the mark says only what the page can know.
    const storage = new Map();
    const page = openPage(storage);
    const events = [said("u0", "Before")];
    page.snapshot({ events });
    await page.send("Taken");
    await page.send("Refused", { status: 409 });
    page.press("On its way");
    const mark = page.state.outbox.find(copy => copy.text === "On its way").mark;
    page.press("Waits behind it");
    assert.equal(page.waits(), 1);

    // A tab saved by the previous page used the whole receipt for its line.
    const saved = "parlor-room:outbox:example";
    const copies = JSON.parse(storage.get(saved));
    copies.find(copy => copy.text === "Refused").line = "Not sent. Tap to try again";
    storage.set(saved, JSON.stringify(copies));

    const reloaded = openPage(storage);
    reloaded.snapshot({ events, delivery: "pending" });
    assert.deepEqual(reloaded.marks(), [["Before", null], ["Refused", "Not sent"], ["On its way", "Not sure"],
      ["Waits behind it", "Not sent"], ["Taken", "Sent"]]);
    assert.equal(reloaded.lines().filter(line => /Check options/.test(line)).length, 3);
    assert.equal(reloaded.waits(), 0);
    reloaded.snapshot({ events: [...events, said("u1", "Taken"), said("u2", "On its way")] });
    assert.deepEqual(reloaded.marks(), [["Before", null], ["Taken", "Received"], ["Refused", "Not sent"],
      ["On its way", "Not sure"], ["Waits behind it", "Not sent"], ["On its way", null]]);
    reloaded.snapshot({ sent_as: { u2: mark } });
    assert.deepEqual(reloaded.marks(), [["Before", null], ["Taken", "Received"], ["Refused", "Not sent"],
      ["On its way", "Received"], ["Waits behind it", "Not sent"]]);

    const again = openPage(storage);
    again.snapshot({ events: [...events, said("u1", "Taken"), said("u2", "On its way")] });
    assert.deepEqual(again.marks().slice(1), [["Taken", null], ["Refused", "Not sent"], ["On its way", null], ["Waits behind it", "Not sent"]]);
    const elsewhere = openPage(storage);
    elsewhere.snapshot({ events: [said("n1", "Another conversation")] });
    assert.deepEqual(elsewhere.marks(), [["Another conversation", null]]);
    assert.deepEqual([...elsewhere.state.recoveredDrafts], ["Refused", "Waits behind it"]);
  }

  const { env } = openPage();
  const draw = item => env.eventRows([item])[0];
  for (const [delivery, word, line] of [["sent", "Sent"], ["delivered", "Received"], ["unsent", "Not sent", "Not sent. Check options"],
    ["unsure", "Not sure", UNSURE]]) {
    const row = draw({ ...said("u1", "Text"), delivery, line, again() {} });
    const [receipt] = withClass(row, "receipt");
    assert.equal(receipt.tag, "span");
    assert.equal(receipt.dataset.word, word);
    assert.equal(receipt.textContent, line ?? word, "the accessible text is the word or the line alone");
    assert.equal(withClass(receipt, "sign")[0]["aria-hidden"], "true");
    // Only a message that did not arrive has something to press.
    assert.deepEqual(nodesIn(receipt).filter(node => node.tag === "button").map(node => node.className), line ? ["again"] : []);
    assert.equal(withClass(receipt, "visually-hidden").length, line ? 0 : 1);
  }
  assert.equal(withClass(draw({ ...reply("a1", "Text"), delivery: "sent" }), "receipt").length, 0);

  // Light and dark: every color of the mark is a token, and both schemes define it.
  const styles = css().replace(/\/\*[\s\S]*?\*\//g, "");
  const rules = styles.match(/[^{}]*\.receipt[^{}]*\{[^{}]*\}/g) ?? [];
  assert.ok(rules.length > 0);
  const used = new Set();
  for (const rule of rules) {
    for (const [, value] of rule.matchAll(/[\s;{](?:color|background|border|border-color):\s*([^;}]+)/g)) {
      if (["0", "none", "inherit", "currentColor"].includes(value.trim())) continue;
      assert.match(value, /^(?:1px )?(?:solid )?var\(--[a-z-]+\)\s*$/, rule);
      used.add(value.match(/--[a-z-]+/)[0]);
    }
  }
  for (const token of used) {
    assert.ok(read("shell/app.css").match(new RegExp(`^\\s*${token}:`, "gm")).length >= 2, `${token} in both schemes`);
  }
  assert.doesNotMatch(styles, /\.sent\b[^{}]*\{[^{}]*dashed/);

  // A room has the same mark: feed.js draws it, and no file of the room has one of its own.
  for (const name of fs.readdirSync(path.join(web, "room-feed")).filter(name => name.endsWith(".js"))) {
    assert.doesNotMatch(read(`room-feed/${name}`), /class="receipt/, name);
  }
}

test().then(() => console.log("Each message sent in this page has one mark: sent, received, not sent or not sure."))
  .catch(error => { console.error(error); process.exitCode = 1; });
