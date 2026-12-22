const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

class Node {
  constructor(tag, text = "", className = "") {
    this.tag = tag;
    this.text = text;
    this.className = className;
    this.children = [];
    this.dataset = {};
    this.classList = { toggle() {} };
  }
  setAttribute() {}
  append(...items) { this.children.push(...items); }
}

const source = fs.readFileSync(path.join(__dirname, "../parlor_room/web/messages/transcript-view.js"), "utf8");
const context = vm.createContext({
  active: { label: "Agent" },
  textElement: (tag, text, className) => new Node(tag, text, className),
  document: { createElement: tag => new Node(tag) },
});
vm.runInContext(fs.readFileSync(path.join(__dirname, "../parlor_room/web/lib/markdown.js"), "utf8").replaceAll("export ", ""), context);
vm.runInContext("const showToolSteps = false;", context);
vm.runInContext(source.replace(/^import .*;$/gm, "").replaceAll("export ", ""), context);

const row = { id: "text", kind: "message", role: "user", text: "Draft", timestamp: 1700000000 };
const exact = context.transcriptRow(row).children[0].children[0];
assert.equal(exact.tag, "time");
assert.equal(exact.dateTime, "2023-11-14T22:13:20.000Z");
assert.doesNotMatch(exact.textContent, /^~/);
assert.match(exact.textContent, /^\d{2}:\d{2}:\d{2}$/);
assert.equal(context.transcriptRow({ ...row, timestamp: null }).children[0].className, "copy markdown");
const reply = { ...row, role: "assistant", duration_seconds: 61.9 };
assert.equal(context.transcriptRow(reply).children[0].children[1].textContent, "Worked for 1m 01s");
assert.equal(context.transcriptRow({ ...reply, duration_seconds: null }).children[0].children.length, 1);
assert.equal(context.transcriptRow({ ...reply, timestamp: null }).children[0].children[0].textContent, "Worked for 1m 01s");
const tools = [1, 2].map(id => ({ ...row, id, kind: "tool", time_source: "turn_start" }));
assert.equal(context.eventRows(tools).length, 1);
const approximate = context.rowTimestamp({ ...row, time_source: "turn_start" });
assert.match(approximate.textContent, /^\d{2}:\d{2}:\d{2}$/);
assert.match(approximate.title, /^Turn started /);
console.log("Exact and approximate timestamps and observed turn durations appear on transcript headers.");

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
