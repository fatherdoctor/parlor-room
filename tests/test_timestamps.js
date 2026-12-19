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

const source = fs.readFileSync(path.join(__dirname, "../parlor_room/web/transcript-view.js"), "utf8");
const context = vm.createContext({
  active: { label: "Agent" },
  textElement: (tag, text, className) => new Node(tag, text, className),
  document: { createElement: tag => new Node(tag) },
});
vm.runInContext(fs.readFileSync(path.join(__dirname, "../parlor_room/web/markdown.js"), "utf8").replaceAll("export ", ""), context);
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
assert.equal(context.transcriptRow(reply).children[0].children[1].textContent, " · Worked for 1m 01s");
assert.equal(context.transcriptRow({ ...reply, duration_seconds: null }).children[0].children.length, 1);
assert.equal(context.transcriptRow({ ...reply, timestamp: null }).children[0].children[0].textContent, "Worked for 1m 01s");
const tools = [1, 2].map(id => ({ ...row, id, kind: "tool", time_source: "turn_start" }));
assert.equal(context.eventRows(tools).length, 1);
const approximate = context.rowTimestamp({ ...row, time_source: "turn_start" });
assert.match(approximate.textContent, /^~/);
assert.match(approximate.title, /^Turn started /);
console.log("Exact and approximate timestamps and observed turn durations appear on transcript headers.");
