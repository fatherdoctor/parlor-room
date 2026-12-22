const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

// Enough of a DOM for lib/markdown.js and for a first draw by the vendored Preact.
class Node {
  constructor(tag) {
    this.tag = tag;
    this.className = "";
    this.children = [];
    this.dataset = {};
    this.parentNode = null;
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
  replaceChildren(...items) { this.children = []; this.append(...items); }
  querySelectorAll() { return []; }
  removeAttribute(key) {
    delete this[key];
  }
  setAttribute(key, value) {
    if (key === "class") this.className = value;
    else if (key.startsWith("data-")) this.dataset[key.slice(5).replace(/-(.)/g, (_, letter) => letter.toUpperCase())] = value;
    else this[key] = value;
  }
  addEventListener() {}
}

const web = path.join(__dirname, "../parlor_room/web");
const context = vm.createContext({
  document: {
    createElement: tag => new Node(tag),
    createTextNode: text => { const node = new Node("#text"); node.textContent = text; return node; },
  },
});
// The vendored module as a script: its exports become globals of the context, as the imports are in the page.
vm.runInContext(`(() => {${fs.readFileSync(path.join(web, "vendor/preact-htm.js"), "utf8").replace(/export\s*\{([^}]*)\};?\s*$/,
  (_, names) => `Object.assign(globalThis, {${names.replace(/(\w+) as (\w+)/g, "$2: $1")}});`)}})();`, context);
vm.runInContext("const showToolSteps = false;", context);
for (const name of ["lib/markdown.js", "messages/transcript-view.js", "messages/receipt.js", "messages/row.js", "messages/rows.js"]) {
  vm.runInContext(fs.readFileSync(path.join(web, name), "utf8").replace(/^import .*;$/gm, "").replaceAll("export ", ""), context);
}
const drawn = item => context.eventRows([item])[0];

const row = { id: "text", kind: "message", role: "user", text: "Draft", timestamp: 1700000000 };
const exact = drawn(row).children[0].children[0];
assert.equal(exact.tag, "time");
assert.equal(exact.dateTime, "2023-11-14T22:13:20.000Z");
assert.doesNotMatch(exact.textContent, /^~/);
assert.match(exact.textContent, /^\d{2}:\d{2}:\d{2}$/);
assert.equal(drawn({ ...row, timestamp: null }).children[0].className, "copy markdown");
const reply = { ...row, role: "assistant", duration_seconds: 61.9 };
assert.equal(drawn(reply).children[0].children[1].textContent, "Worked for 1m 01s");
assert.equal(drawn({ ...reply, duration_seconds: null }).children[0].children.length, 1);
assert.equal(drawn({ ...reply, timestamp: null }).children[0].children[0].textContent, "Worked for 1m 01s");
const tools = [1, 2].map(id => ({ ...row, id, kind: "tool", time_source: "turn_start" }));
assert.equal(context.eventRows(tools).length, 1);
const approximate = drawn({ ...row, time_source: "turn_start" }).children[0].children[0];
assert.match(approximate.textContent, /^\d{2}:\d{2}:\d{2}$/);
assert.match(approximate.title, /^Turn started /);
console.log("Exact and approximate timestamps and observed turn durations appear on transcript headers.");

// A room draws its messages with the same component: the sender above the message, the chip under it.
const roomItem = {
  id: "ab".repeat(16), seq: 7, kind: "message", role: "assistant", text: "The plan is ready.", timestamp: 1700000000,
  sender_id: "planner-b", mentions: [],
};
function roomRow(props) {
  const host = new Node("div");
  context.render(context.html`<${context.MessageRow} ...${props} />`, host);
  assert.equal(host.children.length, 1);
  return host.children[0];
}
const parts = node => node.children.map(child => child.className);
const room = roomRow({ item: roomItem, sender: context.html`<strong>Planner</strong>`, chip: "Answered" });
assert.equal(room.tag, "article");
assert.equal(room.className, "message assistant");
assert.equal(room.dataset.messageId, roomItem.id);
assert.deepEqual(parts(room), ["message-sender", "row-meta", "copy markdown", "message-actions", "message-chip"]);
assert.deepEqual(room.children.map(child => child.textContent),
  ["Planner", exact.textContent, "The plan is ready.", "CopyPlay", "Answered"]);
assert.equal(room.children[0].children[0].tag, "strong", "a sender may be a node");
assert.deepEqual(parts(roomRow({ item: roomItem })), ["row-meta", "copy markdown", "message-actions"]);
const roomNotice = roomRow({ item: { ...roomItem, kind: "notice", role: "system", text: "Wakes stopped." } });
assert.deepEqual(parts(roomNotice), ["row-meta", "copy system-copy"]);
console.log("MessageRow draws a room item with its sender and its chip, and neither when they are not given.");

const handlers = {};
const events = {
  dataset: {},
  addEventListener(type, handler) { handlers[type] = handler; },
  setPointerCapture(id) { this.captured = id; },
  querySelector() { return null; },
};
const selection = { isCollapsed: true };
const phone = { matches: true };
const { declarations } = require("./web_source.js");
const messages = fs.readFileSync(path.join(__dirname, "../parlor_room/web/messages/ui-messages.js"), "utf8");
vm.runInNewContext(declarations(["initReplyActions"], messages) + "\ninitReplyActions();", {
  events, window: { matchMedia: () => phone }, getSelection: () => selection,
});
const pointer = { pointerId: 7, isPrimary: true, button: 0, clientX: 150, clientY: 40, target: { closest: () => null } };
const left = { ...pointer, clientX: 70 };
for (const end of ["pointerup", "pointercancel", "lostpointercapture"]) {
  handlers.pointerdown(pointer);
  handlers.pointermove(left);
  assert.equal(events.dataset.times, "true");
  assert.equal(events.captured, 7);
  handlers[end]({ ...left, target: events });
  assert.equal(events.dataset.times, undefined);
  let prevented = false;
  handlers.click({ detail: 1, preventDefault() { prevented = true; } });
  assert.equal(prevented, true);
}
handlers.pointerdown(pointer);
handlers.pointermove({ ...left, clientY: 160 });
handlers.pointermove(left);
assert.equal(events.dataset.times, undefined);
selection.isCollapsed = false;
handlers.pointerdown(pointer);
handlers.pointermove(left);
assert.equal(events.dataset.times, undefined);
selection.isCollapsed = true;
phone.matches = false;
handlers.pointerdown(pointer);
handlers.pointermove(left);
assert.equal(events.dataset.times, undefined);

phone.matches = true;
const tap = { ...pointer, pointerType: "touch" };
handlers.pointerdown(tap);
handlers.pointerup({ ...tap, target: events });
let opened = 0;
const tapRow = { classList: { contains: () => false, add: () => opened++ } };
const replyTap = { ...tap, target: { closest: selector => selector === ".message" ? tapRow : null } };
handlers.pointerdown(tap);
handlers.pointermove({ ...tap, clientX: 65 });
handlers.pointerup({ ...tap, target: events });
handlers.pointerdown(replyTap);
handlers.pointerup(replyTap);
assert.equal(opened, 1, "a tap immediately after a swipe opens actions once");
