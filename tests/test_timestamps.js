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
  performance,
  document: {
    createElement: tag => new Node(tag),
    createTextNode: text => { const node = new Node("#text"); node.textContent = text; return node; },
  },
});
// The vendored module as a script: its exports become globals of the context, as the imports are in the page.
vm.runInContext(`(() => {${fs.readFileSync(path.join(web, "vendor/preact-htm.js"), "utf8").replace(/export\s*\{([^}]*)\};?\s*$/,
  (_, names) => `Object.assign(globalThis, {${names.replace(/(\w+) as (\w+)/g, "$2: $1")}});`)}})();`, context);
vm.runInContext("const showToolSteps = false;", context);
vm.runInContext(fs.readFileSync(path.join(web, "vendor/marked.umd.js"), "utf8"), context);
for (const name of ["lib/markdown.js", "messages/transcript-view.js", "messages/activity.js", "messages/receipt.js", "messages/bubble.js", "messages/row.js", "messages/rows.js"]) {
  vm.runInContext(fs.readFileSync(path.join(web, name), "utf8").replace(/^import .*;$/gm, "").replaceAll("export ", ""), context);
}
const drawn = item => context.eventRows([item])[0];

const row = { id: "text", kind: "message", role: "user", text: "Draft", timestamp: 1700000000 };
const [copy, stamp] = drawn(row).children[0].children;
assert.equal(copy.className, "copy markdown");
assert.equal(stamp.className, "stamp");
const exact = stamp.children[0];
assert.equal(exact.tag, "time");
assert.equal(exact.dateTime, "2023-11-14T22:13:20.000Z");
assert.match(exact.textContent, /^\d{1,2}:\d{2}(\s[AP]M)?$/, "a time has no seconds");
const stampOf = item => drawn(item).children[0].children[1];
assert.equal(stampOf({ ...row, timestamp: null }), undefined);
const reply = { ...row, role: "assistant", duration_seconds: 61.9 };
assert.equal(stampOf(reply).textContent, `Worked for 1m 01s · ${exact.textContent}`);
assert.equal(stampOf(reply).children[0].title, "Worked for 1m 01s");
assert.equal(stampOf({ ...reply, duration_seconds: null }).textContent, exact.textContent);
assert.equal(stampOf({ ...reply, timestamp: null }).textContent, "Worked for 1m 01s");
const tools = [1, 2].map(id => ({ ...row, id, kind: "tool", time_source: "turn_start" }));
assert.equal(context.eventRows(tools).length, 1);
const approximate = stampOf({ ...row, time_source: "turn_start" }).children[0];
assert.equal(approximate.textContent, exact.textContent);
assert.match(approximate.title, /^Turn started /);
console.log("Exact and approximate times and the time of a turn stand below the text, without seconds.");

// A room and a chat draw the same bubble. Only a room gives it a face and a line with the sender.
const host = new Node("div");
context.render(context.html`<${context.Bubble} id="one" role="agent" face=${context.html`<i>Face</i>`} head=${context.html`<b>Planner</b>`}
  data-seq="7"><p>The plan is ready.</p></${context.Bubble}>`, host);
const [inRoom] = host.children, inChat = drawn(reply);
assert.equal(inRoom.tag, "article");
assert.deepEqual([inRoom.dataset.messageId, inRoom.dataset.seq], ["one", "7"]);
assert.deepEqual(inRoom.children.map(child => child.textContent), ["Face", "PlannerThe plan is ready."]);
for (const [bubble, name] of [[inRoom, "message"], [inChat, "message assistant"]]) {
  assert.deepEqual([bubble.className, bubble.dataset.kind, bubble.dataset.role], [name, "message", "agent"]);
}
assert.deepEqual(inChat.children.map(child => child.className), ["body"]);
assert.equal(drawn(row).dataset.role, "operator");
console.log("A room and a one-on-one chat draw their messages with one bubble.");

const handlers = {};
const events = {
  dataset: {},
  addEventListener(type, handler) { handlers[type] = handler; },
  setPointerCapture(id) { this.captured = id; },
  querySelector() { return null; },
};
const selection = { isCollapsed: true };
const phone = { matches: true };
const { declarations, moduleScript } = require("./web_source.js");
const messages = fs.readFileSync(path.join(__dirname, "../parlor_room/web/messages/ui-messages.js"), "utf8");
vm.runInNewContext(moduleScript("shell/phone.js") + "\n" + declarations(["initReplyActions"], messages) + "\ninitReplyActions();", {
  events, document: { addEventListener() {} }, window: { matchMedia: () => phone, addEventListener() {} }, getSelection: () => selection,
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
