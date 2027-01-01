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
  addEventListener(type, listener) {
    if (type.toLowerCase() === "click") this.press = () => listener.call(this, { type, currentTarget: this });
  }
}

const classes = node => (node.className ?? "").split(" ");
const nodesIn = node => node.children.filter(child => typeof child !== "string").flatMap(child => [child, ...nodesIn(child)]);
const withClass = (node, name) => nodesIn(node).filter(child => classes(child).includes(name));

// `storage` is the one of the tab, which a reload keeps.
function openPage(storage = new Map()) {
  const notice = { text: "" };
  const requests = [];
  let lastId = null;
  let menu = null;
  const streams = [];
  const env = vm.createContext({
    console, crypto, performance,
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
    openNotSentMenu(opener, reason, entries, title) { menu = { reason, entries, title }; },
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
  vm.runInContext(read("vendor/marked.umd.js"), env);
  for (const name of ["lib/markdown.js", "messages/transcript-view.js", "messages/activity.js", "messages/receipt.js", "messages/bubble.js", "messages/row.js", "messages/rows.js"]) {
    vm.runInContext(read(name).replace(/^import .*;$/gm, "").replaceAll("export ", ""), env);
  }
  vm.runInContext(moduleScript("messages/ui-outbox.js") + declarations([
    "renderEvents", "sameTranscriptEvent", "STALE_DRAFT", "STALE_DRAFT_KEPT", "sendBlockReason", "hasPermissionPrompt",
    "renderFooter", "takeUnreadBack", "answered", "SEND_ANSWER_MS", "keepStaleDraft", "sendMessage", "showOwnMessage", "mayTakeNext", "emptyOutbox", "put", "namedRefusal", "refusedChange", "sendAgain", "STALL_MS", "connectSession", "newSessionState",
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
    // What a press on the first of these lines opens.
    openMenu() {
      withClass(env.events, "again")[0].press();
      return menu;
    },
    // Every row in its order: the text of a message, or the words of a line of steps or of a diff.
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
    // The menu says which refusal it was. Words for the person (422) and an unknown end (503) have the reason they had.
    const writeOff = { status: 409, error: "write_off" };
    const refusals = new Set();
    for (const [name, answer, mark, line, reason] of [
      ["writing is off", writeOff, "Not sent", "Not sent. Check options", /\boff\b/],
      ["any other 409", { status: 409, error: "The input was invalid, disabled, or no longer current" }, "Not sent",
        "Not sent. Check options", /\bnow\b.*\bchat\b.*Send again/],
      ["the chat is gone", { status: 404, error: "Unknown session" }, "Not sent", "Not sent. Check options", /\bno longer here\b/],
      ["words of the server", { status: 422, message: "The agent has ended." }, "Not sent", "Not sent. Check options",
        /^The agent has ended\.$/],
      ["nobody knows", { status: 503 }, "Not sure", UNSURE, /^Look before you send it again\.$/],
    ]) {
      const page = openPage();
      page.snapshot();
      await page.send("Hello", answer);
      assert.deepEqual([page.marks(), page.lines()], [[["Hello", mark]], [line]], name);
      const menu = page.openMenu();
      assert.match(menu.reason, reason, name);
      if ([404, 409].includes(answer.status)) refusals.add(menu.reason);
      if (answer === writeOff) assert.ok(page.env.refusedChange("edit", answer).line.endsWith(` ${menu.reason}`), "as for Edit");
      assert.equal(menu.entries.map(entry => entry.words).join(), "Send again,Edit,Remove", name);
      menu.entries[0].act();
      menu.entries[0].act();
      assert.equal(page.waits(), 1, `${name}: Send again sends once`);
      await page.answer({ ok: true, delivery: "confirmed" });
      assert.deepEqual([page.marks(), page.waits()], [[["Hello", "Received"]], 0], name);
    }
    assert.equal(refusals.size, 3, "each refusal has its own reason");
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
  // A message that arrives late keeps its place between the ones that were sent around it and failed, also after a reload.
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
    const order = mark => [["Before", null], ["C", "Not sent"], [arrived, mark], ["B", "Not sent"], ["Answer", null]];
    page.snapshot({ events, sent_as, delivery: null });
    assert.deepEqual(page.marks(), order("Received"), match);
    const reloaded = openPage(storage);
    reloaded.snapshot({ events, sent_as });
    assert.deepEqual(reloaded.marks(), order(null), `${match} after a reload`);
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

  testNotSentMenu();
}

function testNotSentMenu() {
  const { FakeNode } = require("./test_device_prefs.js");
  for (const [surface, mountClass, listClass, listId] of [["chat", "conversation", "events", "events"], ["room", "room", "feed", ""]]) {
    const observers = [];
    let body;
    class MenuNode extends FakeNode {
      constructor(tag, data) {
        super(tag, data);
        Object.assign(this, { className: "", role: "", modal: false, onclose: null, onkeydown: null });
      }
      get parentElement() { return this.parentNode; }
      get isConnected() { for (let node = this; node; node = node.parentNode) if (node === body) return true; return false; }
      contains(other) { for (let node = other; node; node = node.parentNode) if (node === this) return true; return false; }
      matches(selector) {
        return selector.split(",").some(part => {
          const item = part.trim();
          if (item === ".receipt .again") return this.className.split(" ").includes("again") && Boolean(this.parentNode?.closest(".receipt"));
          if (item === ".message[data-message-id]") return this.className.split(" ").includes("message") && this.dataset.messageId !== undefined;
          if (item === "[role=menuitem]") return this.role === "menuitem";
          if (item[0] === "#") return this.id === item.slice(1);
          if (item[0] === ".") return this.className.split(" ").includes(item.slice(1));
          return this.localName === item;
        });
      }
      closest(selector) { for (let node = this; node; node = node.parentNode) if (node.matches(selector)) return node; return null; }
      querySelector(selector) { return this.all(node => node.matches(selector))[0] ?? null; }
      querySelectorAll(selector) { return this.all(node => node.matches(selector)); }
      setAttribute(key, value) {
        super.setAttribute(key, value);
        if (key === "class") this.className = String(value);
        else if (key.startsWith("data-")) this.dataset[key.slice(5).replace(/-(.)/g, (_, letter) => letter.toUpperCase())] = String(value);
        else this[key] = String(value);
      }
      removeChild(item) {
        super.removeChild(item);
        for (const node of [item, ...item.all(one => one.localName === "dialog")]) if (node.localName === "dialog") node.modal = false;
      }
      remove() { this.parentNode?.removeChild(this); }
      removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] ?? []).filter(one => one !== fn); }
      focus() { doc.activeElement = this; }
      showModal() { this.open = true; this.modal = true; }
      close() { this.open = false; this.modal = false; doc.activeElement = body; this.fire("close"); }
    }
    body = new MenuNode("body");
    const doc = { body, activeElement: body, createElement: tag => new MenuNode(tag), createTextNode: text => new MenuNode(null, text) };
    const env = vm.createContext({
      document: doc,
      window: { matchMedia: () => ({ matches: false }), addEventListener() {}, removeEventListener() {} },
      MutationObserver: class {
        constructor(callback) { this.callback = callback; this.active = false; }
        observe() { this.active = true; observers.push(this); }
        disconnect() { this.active = false; }
      },
    });
    vm.runInContext(`(() => {${read("vendor/preact-htm.js").replace(/export\s*\{([^}]*)\};?\s*$/,
      (_, names) => `Object.assign(globalThis, {${names.replace(/(\w+) as (\w+)/g, "$2: $1")}});`)}})();`, env);
    for (const name of ["core/store.js", "shell/phone.js", "lib/anchored-dialog.js", "messages/not-sent.js"]) {
      vm.runInContext(read(name).replace(/^import .*;$/gm, "").replaceAll("export ", ""), env);
    }
    const activeSlice = env.createSlice("activeId", "rivet");
    const notify = () => { for (const observer of [...observers]) if (observer.active) observer.callback(); };
    const makeRow = id => {
      const row = Object.assign(new MenuNode("article"), { className: "message", dataset: { messageId: id } });
      const receipt = Object.assign(new MenuNode("span"), { className: "receipt" });
      const button = Object.assign(new MenuNode("button"), { className: "again" });
      receipt.append(button);
      row.append(receipt);
      return { row, button };
    };
    const mount = Object.assign(new MenuNode("main"), { className: mountClass });
    const list = Object.assign(new MenuNode("div"), { className: listClass, id: listId });
    mount.append(list);
    body.append(mount);
    const entries = [{ words: "Send again", act() {} }, { words: "Edit", act() {} }, { words: "Remove", act() {} }];

    const first = makeRow("m1");
    list.append(first.row);
    env.openNotSentMenu(first.button, "Could not send.", entries, "Not sent");
    const dialog = mount.querySelector("dialog");
    assert.ok(dialog?.open && dialog.modal && !list.contains(dialog), `${surface}: modal outside list`);
    const rebuilt = makeRow("m1");
    list.replaceChildren(rebuilt.row);
    notify();
    assert.deepEqual([dialog.isConnected, dialog.open, dialog.modal], [true, true, true], `${surface}: stays modal after rebuild`);
    dialog.close();
    assert.deepEqual([dialog.isConnected, doc.activeElement], [false, rebuilt.button], `${surface}: closes and focuses refreshed button`);
    env.openNotSentMenu(rebuilt.button, "Could not send.", entries, "Not sent");
    const second = mount.querySelector("dialog");
    list.replaceChildren();
    notify();
    assert.equal(second.isConnected, false, `${surface}: closes when message is gone`);
    const thirdRow = makeRow("m1");
    list.append(thirdRow.row);
    env.openNotSentMenu(thirdRow.button, "Could not send.", entries, "Not sent");
    const third = mount.querySelector("dialog");
    activeSlice.update(() => "moss");
    assert.equal(third.isConnected, false, `${surface}: closes on chat switch`);
  }
}

// tests/test_failed_message_place.js takes the page from here; the checks run only when this file is started itself.
module.exports = { openPage, reply, said };

if (require.main === module) {
  test().then(() => console.log("Each message sent in this page has one mark: sent, received, not sent or not sure."))
    .catch(error => { console.error(error); process.exitCode = 1; });
}
