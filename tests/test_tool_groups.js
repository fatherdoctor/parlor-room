const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

// Enough of a DOM for the page's scripts and for a first draw by the vendored Preact.
function node(tag, text = "", className = "") {
  return {
    tag, className, dataset: {}, children: text ? [text] : [], open: false, classList: { add() {} }, parentNode: null,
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
}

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
assert.equal(rows.length, 4);
assert.equal(rows[0].open, false);
assert.equal(rows[0].children[0].children[1].children[1].textContent, "Ran 18 tool calls");
assert.match(textOf(rows[0].children[0]), / · failed$/);
assert.equal(rows[0].children[1].children.length, 18);
assert.equal(rows[0].children[1].children[0].children[1].children[0].children[0].textContent, longOutput);
assert.equal(rows[1].tag, "article");
assert.equal(rows[2].children[0].children[1].children[1].textContent, "Ran 2 tool calls");
assert.doesNotMatch(textOf(rows[2].children[0]), /failed/);
assert.equal(rows[3].open, false);
assert.equal(rows[3].children[0].children[1].children[0].textContent, "Received a message from another session");
assert.equal(textOf(sandbox.eventRows([{ ...peer, direction: "sent" }])[0].children[0]),
  "Sent a message to another session");
assert.equal(textOf(rows[3].children[1]), "A message from another session.");
assert.equal(sandbox.eventRows(tools, new Map([["1", true]]))[0].open, true);
const pair = tools.slice(0, 2).map(item => ({ ...item, call_id: "same-call" }));
const disclosure = sandbox.eventRows(pair)[0];
assert.equal(disclosure.children[0].children[1].children[1].textContent, "Ran 1 tool call");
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
assert.equal(textOf(sentRows[0].children[0]), "Sent a message to another session · failed");
assert.equal(sentRows[0].children[1].children[1].dataset.activityId, "result");
assert.match(textOf(sentRows[0].children[1].children[1]), /Result with \*\*literal\*\* markup\.\nFinal line\./);
assert.equal(sentRows[2].children[1].children[0].dataset.activityId, "unrelated");
assert.equal(sandbox.eventRows([sent, result], new Map([["sent", false], ["result", true]]))[0].open, false);
assert.equal(sandbox.eventRows([peer, result]).length, 2);
assert.equal(sandbox.eventRows([sent, { ...result, tool_result: false }]).length, 2);
assert.equal(sandbox.eventRows([result, sent]).length, 2);
assert.equal(sandbox.eventRows([sent, result, { ...result, id: "duplicate" }])[1].children[1].children.length, 2);
assert.equal(sandbox.hasPeerResultChanges([sent, message], [result]), true);
assert.equal(sandbox.hasPeerResultChanges([sent, result], [{ ...result, id: "duplicate" }]), true);
assert.equal(sandbox.hasPeerResultChanges([sent, message], [unrelated]), false);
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
  const oldPeer = sandbox.events.firstElementChild;
  state.events.push({ ...message, id: "next" });
  sandbox.renderEvents(state);
  assert.equal(sandbox.events.firstElementChild, oldPeer, "ordinary appends keep existing disclosures");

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
