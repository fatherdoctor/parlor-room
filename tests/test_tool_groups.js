const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

// Enough of a DOM for the page's scripts and for a first draw by the vendored Preact.
function node(tag, text = "", className = "") {
  const result = {
    tag, className, dataset: {}, children: text ? [text] : [], open: false, parentNode: null,
    classList: { add() {}, contains(name) { return result.className.split(" ").includes(name); } },
    remove() { this.parentNode.children.splice(this.parentNode.children.indexOf(this), 1); },
    get lastElementChild() { return this.children.at(-1) ?? null; },
    set textContent(value) { this.children = [String(value)]; },
    get textContent() { return this.children.map(textOf).join(""); },
    get childNodes() { return this.children; },
    get firstChild() { return this.children[0] ?? null; },
    get firstElementChild() { return this.children[0] ?? null; },
    get nextSibling() { return this.parentNode?.children[this.parentNode.children.indexOf(this) + 1] ?? null; },
    setAttribute(key, value) {
      if (key === "class") this.className = value;
      else if (key.startsWith("data-")) this.dataset[key.slice(5).replace(/-(.)/g, (_, letter) => letter.toUpperCase())] = value;
    },
    addEventListener() {},
    append(...children) {
      for (const child of children) if (typeof child !== "string") child.parentNode = this;
      this.children.push(...children);
    },
    appendChild(child) { this.append(child); return child; },
    replaceChildren(...children) { this.children = []; this.append(...children); },
    querySelectorAll(selector) {
      return this.children.flatMap(child => {
        const match = selector === "details.activity" && child.tag === "details" && child.className.split(" ").includes("activity")
          || selector === "[data-activity-id]" && child.dataset?.activityId !== undefined;
        return [...(match ? [child] : []), ...(child.querySelectorAll?.(selector) ?? [])];
      });
    },
    querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; },
  };
  return result;
}

// The finished text of a line of steps, and its text while the agent works.
const lineOf = row => row.children[0].children.filter(child => /activity-(done|time)/.test(child.className)).map(textOf).join(" ");
const nowOf = row => textOf(row.children[0].children.find(child => child.className?.includes("activity-now")));

function textOf(node) {
  return typeof node === "string" ? node : node.textContent;
}

const web = path.join(__dirname, "../parlor_room/web");
const file = process.env.BASELINE_APP ? fs.readFileSync(process.env.BASELINE_APP, "utf8")
  : ["transcript-view.js", "receipt.js", "bubble.js", "row.js", "rows.js"].map(name => fs.readFileSync(path.join(web, "messages", name), "utf8")).join("\n");
const source = process.env.BASELINE_APP ? file.slice(file.indexOf("function isToolStep("), file.indexOf("function renderEvents(")) : file;
const part = source.replace(/^import .*;$/gm, "").replaceAll("export ", "");
assert.match(fs.readFileSync(path.join(web, "settings/settings.js"), "utf8"), /export const showToolSteps = false;/);
const sandbox = {
  document: { createElement: tag => node(tag), createTextNode: text => node("#text", String(text)) },
  textElement: node, active: { label: "Assistant" },
};
vm.createContext(sandbox);
// The vendored module as a script: its exports become globals of the context, as the imports are in the page.
vm.runInContext(`(() => {${fs.readFileSync(path.join(web, "vendor/preact-htm.js"), "utf8").replace(/export\s*\{([^}]*)\};?\s*$/,
  (_, names) => `Object.assign(globalThis, {${names.replace(/(\w+) as (\w+)/g, "$2: $1")}});`)}})();`, sandbox);
vm.runInContext(fs.readFileSync(path.join(web, "lib/markdown.js"), "utf8").replaceAll("export ", ""), sandbox);
vm.runInContext("let showToolSteps = false;", sandbox);
vm.runInContext(part, sandbox);
const longOutput = "Example output\\n\n".repeat(180) + "The final line.";
const tools = Array.from({ length: 18 }, (_, id) => ({ id, kind: "tool", role: "system", text: longOutput, summary: "Example output", timestamp: 1700000000, time_source: "received" }));
tools[5] = { ...tools[5], kind: "notice", text: "Tool failed" };
const message = { id: "message", kind: "message", role: "assistant", text: "Done." };
const peer = { id: "peer", kind: "peer", role: "user", direction: "received", text: "**A message from another session.**" };
const rows = sandbox.eventRows([...tools, message, ...tools.slice(0, 2), peer]);
assert.equal(rows.length, 3, "one line between two bubbles, whatever is in it");
assert.equal(rows[0].open, false);
assert.equal(lineOf(rows[0]), "Ran 18 tools · 1 failed");
assert.equal(rows[0].children[1].children.length, 18);
assert.equal(rows[0].children[1].children[0].children[1].children[0].children[0].textContent, longOutput);
assert.equal(rows[1].tag, "article");
assert.equal(lineOf(rows[2]), "Ran 2 tools · 1 message from a colleague");
assert.equal(rows[2].open, false);
assert.equal(textOf(rows[2].children[1].children[2]), "Message from a colleagueA message from another session.");
assert.equal(lineOf(sandbox.eventRows([{ ...peer, direction: "sent" }])[0]), "Sent 1 message");
assert.equal(sandbox.eventRows(tools, new Map([["1", true]]))[0].open, true);
const pair = tools.slice(0, 2).map(item => ({ ...item, call_id: "same-call" }));
const disclosure = sandbox.eventRows(pair)[0];
assert.equal(lineOf(disclosure), "Ran 1 tool");
assert.equal(disclosure.children[1].children.length, 2);
const sent = { ...peer, id: "sent", direction: "sent", call_id: "peer-call" };
const result = {
  id: "result", kind: "tool", role: "system", tool_result: true, call_id: sent.call_id,
  text: "Result with **literal** markup.\nFinal line.", summary: "Tool failed", failed: true,
};
const unrelated = { ...result, id: "unrelated", call_id: "unrelated-call", failed: false };
const sentRows = sandbox.eventRows([sent, message, unrelated, result], new Map([["sent", true]]));
assert.equal(sentRows.length, 3);
assert.equal(sentRows[0].open, true);
assert.equal(lineOf(sentRows[0]), "Sent 1 message · 1 failed", "the result is no tool of its own");
assert.equal(sentRows[0].children[1].children[1].dataset.activityId, "result");
assert.match(textOf(sentRows[0].children[1].children[1]), /Result with \*\*literal\*\* markup\.\nFinal line\./);
assert.equal(sentRows[2].children[1].children[0].dataset.activityId, "unrelated");
assert.equal(sandbox.eventRows([sent, message, result]).length, 2, "a result that stands above leaves no empty line");
assert.equal(lineOf(sandbox.eventRows([sent, result, { ...result, id: "duplicate" }])[0]), "Ran 1 tool · sent 1 message · 1 failed");
assert.equal(sandbox.hasPeerResultChanges([sent, message], [result]), true);
assert.equal(sandbox.hasPeerResultChanges([sent, result], [{ ...result, id: "duplicate" }]), true);
assert.equal(sandbox.hasPeerResultChanges([sent, message], [unrelated]), false);

// A turn of a real shape: the times of its bubbles say how long the steps took.
const at = 1700000000;
const step = (id, summary, timestamp, more = {}) => ({ id, kind: "tool", role: "system", text: "Text", summary, call_id: id, timestamp, ...more });
const ask = { id: "ask", kind: "message", role: "user", text: "Look", timestamp: at };
const reply = (id, timestamp, more = {}) => ({ id, kind: "message", role: "assistant", text: "Found.", timestamp, ...more });
const note = { id: "note", kind: "notice", role: "system", text: "[Request interrupted by user]", timestamp: at + 9 };
const from = direction => ({ id: direction, kind: "peer", role: "system", text: "Text", direction, timestamp: at + 8 });
const busy = [step("a", "Bash", at + 2), step("b", "Read", at + 3), from("received"), from("sent"), { ...from("received"), id: "more" }, note];
assert.equal(lineOf(sandbox.eventRows([ask, ...busy, reply("r", at + 40)])[1]),
  "Ran 2 tools · sent 1 message · 2 from colleagues · 1 note · 40s");
assert.equal(lineOf(sandbox.eventRows([ask, ...busy, reply("r", at + 40, { duration_seconds: 41.4 })])[1]).split(" · ").at(-1), "41s", "the time of the turn");
assert.equal(lineOf(sandbox.eventRows([ask, note])[1]), "[Request interrupted by user]", "a notice alone says what it is");
const longAgo = reply("old", at - 9000, { duration_seconds: 5 });
assert.equal(lineOf(sandbox.eventRows([longAgo, step("a", "Bash", at), reply("r", at + 6)])[1]), "Ran 1 tool · 6s", "a pause is no work");
assert.equal(lineOf(sandbox.eventRows([reply("old", at - 9000), from("received"), reply("r", at + 10)])[1]), "1 message from a colleague · 2s");
assert.equal(lineOf(sandbox.eventRows([ask, step("a", "Bash", at + 4), { ...ask, id: "late", timestamp: at + 9000 }])[1]), "Ran 1 tool · 4s");
assert.equal(lineOf(sandbox.eventRows([ask, step("a", "Bash", at, { time_source: "turn_start" }), { ...ask, id: "late" }])[1]), "Ran 1 tool");
assert.equal(nowOf(sandbox.eventRows([ask, step("a", "mcp__harbor__tides", at + 2)])[1]), "Working · tides · ran 1 tool");
assert.equal(nowOf(sandbox.eventRows([ask, step("a", "Bash", at + 2), step("x", "Tool result", at + 3, { call_id: "a", tool_result: true })])[1]),
  "Working · ran 1 tool");
console.log("All steps between two bubbles are one line: what ran, who wrote, and how long it took.");
if (!process.env.BASELINE_APP) {
  const { declarations, moduleScript } = require("./web_source.js");
  sandbox.sendAgain = () => {};
  vm.runInContext(moduleScript("messages/ui-outbox.js"), sandbox);
  sandbox.events = node("section");
  sandbox.conversationHistory = { scrollHeight: 100, scrollTop: 0, clientHeight: 100 };
  vm.runInContext("let displayedActivity = null;", sandbox);
  vm.runInContext(declarations(["renderEvents", "sameTranscriptEvent"]), sandbox);
  const state = { generation: "fixture", events: [sent, message] };
  sandbox.renderEvents(state);
  sandbox.events.firstElementChild.open = true;
  state.events = [sent, message, result, unrelated];
  sandbox.renderEvents(state);
  assert.equal(sandbox.events.children.length, 3);
  assert.equal(sandbox.events.firstElementChild.open, true);
  assert.match(textOf(sandbox.events.firstElementChild), /Final line\./);
  assert.equal(lineOf(sandbox.events.lastElementChild), "Ran 1 tool");
  const oldPeer = sandbox.events.firstElementChild, answer = sandbox.events.children[1];
  state.events.push({ ...message, id: "next" });
  sandbox.renderEvents(state);
  assert.equal(sandbox.events.firstElementChild, oldPeer, "ordinary appends keep existing disclosures");
  state.events.push({ ...unrelated, id: "one", call_id: "one" });
  sandbox.renderEvents(state);
  sandbox.events.lastElementChild.open = true;
  state.events.push({ ...unrelated, id: "two", call_id: "two" }, { ...peer, id: "late" });
  sandbox.renderEvents(state);
  assert.equal(sandbox.events.children.length, 5);
  assert.equal(lineOf(sandbox.events.lastElementChild), "Ran 2 tools · 1 message from a colleague", "new steps join the last line");
  assert.equal(sandbox.events.lastElementChild.open, true, "and it stays open");
  assert.equal(sandbox.events.children[1], answer, "no other row is built again");

  const sentRow = sandbox.eventRows([{ id: "sent-1", role: "user", text: "Immediate copy", sent: true }])[0];
  assert.equal(sentRow.className, "message user sent");
  assert.equal(sentRow.dataset.sent, "true");
  assert.deepEqual(sentRow.children.slice(0, 2).map(textOf), ["Immediate copy", "Sent"], "the mark follows the text");
  assert.equal(sentRow.dataset.rawText, "Immediate copy");
}
for (const item of [{ ...tools[0], summary: "Command" }, { ...tools[0], timestamp: null },
  { ...tools[0], time_source: "turn_start" }]) {
  assert.equal(sandbox.eventRows([item])[0].children[1].children.length, 1);
}
vm.runInContext("showToolSteps = true", sandbox);
assert.equal(sandbox.eventRows(tools)[0].open, true);
assert.equal(sandbox.eventRows(tools, new Map([["1", false]]))[0].open, false);
assert.equal(sandbox.eventRows([peer])[0].open, false);
console.log("Consecutive tool rows share one disclosure. Every tool and peer body stays available.");

const turns = sandbox.eventRows([message, { role: "user", text: "Next" }, message, peer, ...tools]);
assert.equal(turns[0].dataset.currentTurn, "false");
assert.equal(turns[2].dataset.currentTurn, "true");
const actions = turns[2].children.find(child => child.className === "message-actions");
assert.equal(textOf(actions), "CopyPlay");
assert.equal(turns[3].children.some(child => child.className === "message-actions"), false);
console.log("A peer row does not start a user turn. Replies offer Copy and Play.");
