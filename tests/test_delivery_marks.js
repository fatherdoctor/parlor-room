// The mark on the bubble of each message sent in this page: "Sent", "Received" or "Not confirmed". The test runs the
// page's own send, stream and row code on a small DOM.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const { css, declarations, web } = require("./web_source.js");
const read = name => fs.readFileSync(path.join(web, name), "utf8");
const UNCONFIRMED = "Delivery could not be confirmed. Check the terminal before sending again.";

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

function openPage() {
  const notice = { text: "" };
  const requests = [];
  const streams = [];
  const env = vm.createContext({
    console,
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
  for (const name of ["lib/markdown.js", "messages/transcript-view.js", "messages/row.js", "messages/rows.js"]) {
    vm.runInContext(read(name).replace(/^import .*;$/gm, "").replaceAll("export ", ""), env);
  }
  vm.runInContext(declarations([
    "isUserTranscriptEntry", "sentBaseline", "clearSentMessages", "reconcileSentMessages", "recordSentMessage",
    "renderEvents", "sameTranscriptEvent", "STALE_DRAFT", "STALE_DRAFT_KEPT", "sendBlockReason", "hasPermissionPrompt",
    "renderFooter", "keepStaleDraft", "sendMessage", "STALL_MS", "connectSession", "newSessionState",
  ]), env);
  const state = env.newSessionState();
  env.states.set("example", state);
  env.connectSession();

  let last = { status: "Connected", send: true, generation: "gen-1", events: [], pending: [], delivery: null };
  return {
    env, state, notice,
    // The server sends whole snapshots; a test names only what changed.
    snapshot(change = {}) {
      last = { ...last, ...change };
      streams.at(-1).listeners.snapshot({ data: JSON.stringify(last) });
    },
    async send(text, failure) {
      env.message.value = state.draft = text;
      state.draftGeneration = state.generation;
      const sending = env.sendMessage();
      const request = requests.shift();
      assert.equal(request?.url, "/api/send");
      if (failure) request.reject(failure);
      else request.resolve();
      await sending;
    },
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

const said = (id, text) => ({ id, role: "user", kind: "message", text, timestamp: 1700000000 });
const reply = (id, text) => ({ ...said(id, text), role: "assistant" });

async function test() {
  {
    // Sent, then received. The copy and the transcript entry never both show, and no line says "Delivered."
    const page = openPage();
    const old = said("u0", "Hello");
    page.snapshot({ events: [old] });
    assert.deepEqual(page.marks(), [["Hello", null]], "a message from before this page has no mark");
    await page.send("Hello");
    assert.deepEqual(page.marks(), [["Hello", null], ["Hello", "Sent"]]);
    page.snapshot({ delivery: "pending" });
    assert.deepEqual(page.marks(), [["Hello", null], ["Hello", "Sent"]]);
    page.snapshot({ delivery: "confirmed", events: [old, said("u1", "Hello")] });
    assert.deepEqual(page.marks(), [["Hello", null], ["Hello", "Received"]]);
    assert.equal(page.notice.text, "");
    page.snapshot({ events: [old, said("u1", "Hello"), reply("a1", "Hi")] });
    assert.deepEqual(page.marks(), [["Hello", null], ["Hello", "Received"], ["Hi", null]]);

    // The mark stands directly after the text, so a screen reader says it there. The time has no part in it.
    const [marked] = withClass(page.env.events.children[1], "marked");
    assert.deepEqual(marked.children.map(child => child.className), ["copy markdown", "receipt"]);
    assert.deepEqual(withClass(page.env.events.children[1], "row-meta")[0].children.map(child => child.className), ["row-time"]);

    const reloaded = openPage();
    reloaded.snapshot({ delivery: "confirmed", events: [old, said("u1", "Hello")] });
    assert.deepEqual(reloaded.marks(), [["Hello", null], ["Hello", null]], "a reload leaves no mark");
    assert.equal(reloaded.notice.text, "");
  }
  {
    // The gate could not confirm it. The text comes late, while the server still says "unconfirmed".
    const page = openPage();
    page.snapshot();
    await page.send("Late");
    page.snapshot({ delivery: "pending" });
    page.snapshot({ delivery: "unconfirmed" });
    assert.deepEqual(page.marks(), [["Late", "Not confirmed"]]);
    assert.equal(page.notice.text, UNCONFIRMED);
    page.snapshot({ delivery: null });
    assert.deepEqual(page.marks(), [["Late", "Not confirmed"]], "the mark outlives the server's warning");
    page.snapshot({ delivery: "unconfirmed" });
    page.snapshot({ events: [said("u1", "Late")] });
    assert.deepEqual(page.marks(), [["Late", "Received"]]);
    assert.equal(page.notice.text, "", "the line goes with the late text");

    // The word on the message before does not reach the next one.
    await page.send("Next");
    assert.deepEqual(page.marks(), [["Late", "Received"], ["Next", "Sent"]]);
    assert.equal(page.notice.text, "");
  }
  {
    // The send failed: the text is in the field again, and its row says so until the text comes or is sent again.
    const page = openPage();
    page.snapshot();
    await page.send("Fails", { status: 503 });
    assert.deepEqual(page.marks(), [["Fails", "Not confirmed"]]);
    assert.equal(page.env.message.value, "Fails");
    assert.equal(page.notice.text, UNCONFIRMED);
    page.snapshot({ events: [said("u1", "Fails")] });
    assert.deepEqual(page.marks(), [["Fails", "Received"]]);
    assert.equal(page.notice.text, "");

    await page.send("Again", { status: 503 });
    await page.send("Again", { status: 503 });
    assert.deepEqual(page.marks(), [["Fails", "Received"], ["Again", "Not confirmed"]]);
    await page.send("Again");
    assert.deepEqual(page.marks(), [["Fails", "Received"], ["Again", "Sent"]]);
  }
  {
    // Messages queued behind a turn stay "Sent" until each arrives; one entry can bring several.
    const page = openPage();
    page.snapshot({ status: "Working", controls: { active: true } });
    for (const text of ["One", "Two", "Three"]) await page.send(text);
    page.snapshot({ events: [reply("a1", "Busy")] });
    assert.deepEqual(page.marks(), [["Busy", null], ["One", "Sent"], ["Two", "Sent"], ["Three", "Sent"]]);
    page.snapshot({ events: [reply("a1", "Busy"), said("u1", "One")] });
    assert.deepEqual(page.marks(), [["Busy", null], ["One", "Received"], ["Two", "Sent"], ["Three", "Sent"]]);
    page.snapshot({ events: [reply("a1", "Busy"), said("u1", "One"), said("u2", "Two\nThree")] });
    assert.deepEqual(page.marks(), [["Busy", null], ["One", "Received"], ["Two\nThree", "Received"]]);
  }
  {
    // Two messages with the same text: each has its own mark.
    const page = openPage();
    page.snapshot();
    await page.send("Repeat");
    page.snapshot({ delivery: "unconfirmed" });
    await page.send("Repeat");
    assert.deepEqual(page.marks(), [["Repeat", "Not confirmed"], ["Repeat", "Sent"]]);
    page.snapshot({ delivery: "confirmed", events: [said("u1", "Repeat")] });
    assert.deepEqual(page.marks(), [["Repeat", "Received"], ["Repeat", "Not confirmed"]]);
    page.snapshot({ events: [said("u1", "Repeat"), said("u2", "Repeat")] });
    assert.deepEqual(page.marks(), [["Repeat", "Received"], ["Repeat", "Received"]]);
  }
  {
    // A reconnect, with the same generation or a new one, changes no mark.
    const page = openPage();
    const before = [said("u0", "Before"), said("u1", "First")];
    page.snapshot({ events: [before[0]] });
    await page.send("First");
    page.snapshot({ events: before });
    await page.send("Second");
    page.snapshot({ delivery: "unconfirmed" });
    await page.send("Third");
    page.snapshot({ delivery: "pending" });
    const marks = [["Before", null], ["First", "Received"], ["Second", "Not confirmed"], ["Third", "Sent"]];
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
    assert.deepEqual(page.marks(), [...marks.slice(0, 2), ["Third", "Received"], ["Second", "Not confirmed"]]);
    // Another conversation shows none of them.
    page.snapshot({ generation: "gen-4", delivery: null, events: [said("n1", "Second")] });
    assert.deepEqual(page.marks(), [["Second", null]]);
  }

  const { env } = openPage();
  const draw = item => env.eventRows([item])[0];
  for (const [delivery, word] of [["sent", "Sent"], ["delivered", "Received"], ["unconfirmed", "Not confirmed"]]) {
    const row = draw({ ...said("u1", "Text"), delivery });
    const [receipt] = withClass(row, "receipt");
    assert.equal(receipt.tag, "span");
    assert.equal(receipt.dataset.word, word);
    assert.equal(receipt.textContent, word, "the accessible text is the word alone");
    const [sign] = withClass(receipt, "sign");
    assert.equal(sign["aria-hidden"], "true");
    const [label] = withClass(receipt, "word");
    assert.equal(label["aria-hidden"], undefined);
    assert.equal(classes(label).includes("visually-hidden"), delivery !== "unconfirmed");
    for (const node of [receipt, ...nodesIn(receipt)]) {
      assert.ok(["span", "#text"].includes(node.tag), "the mark is no control");
      for (const key of ["tabindex", "tabIndex", "role"]) assert.equal(node[key], undefined, "the mark takes no focus");
    }
  }
  assert.equal(withClass(draw({ ...reply("a1", "Text"), delivery: "sent" }), "receipt").length, 0);

  // Light and dark: every color of the mark is a token, and both schemes define it.
  const styles = css().replace(/\/\*[\s\S]*?\*\//g, "");
  const rules = styles.match(/[^{}]*\.receipt[^{}]*\{[^{}]*\}/g) ?? [];
  assert.ok(rules.length > 0);
  const used = new Set();
  for (const rule of rules) {
    for (const [, value] of rule.matchAll(/[\s;{](?:color|background|border|border-color):\s*([^;}]+)/g)) {
      if (value.trim() === "0") continue;
      assert.match(value, /^(?:1px )?(?:solid )?var\(--[a-z-]+\)\s*$/, rule);
      used.add(value.match(/--[a-z-]+/)[0]);
    }
  }
  for (const token of used) {
    assert.ok(read("shell/app.css").match(new RegExp(`^\\s*${token}:`, "gm")).length >= 2, `${token} in both schemes`);
  }
  assert.doesNotMatch(styles, /\.sent\b[^{}]*\{[^{}]*dashed/);

  // The room draws its own rows, without a mark.
  for (const name of fs.readdirSync(path.join(web, "room-feed")).filter(name => name.endsWith(".js"))) {
    assert.doesNotMatch(read(`room-feed/${name}`), /class="receipt|<\$\{MessageRow\}/, name);
  }
}

test().then(() => console.log("Each message sent in this page has one mark: sent, received or not confirmed."))
  .catch(error => { console.error(error); process.exitCode = 1; });
