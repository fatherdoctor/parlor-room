const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function node(tag, textContent = "", className = "") {
  return {
    tag, textContent, className, dataset: {}, children: [], open: false, classList: { add() {} },
    get firstElementChild() { return this.children[0] ?? null; },
    setAttribute() {},
    append(...children) { this.children.push(...children); },
    replaceChildren(...children) { this.children = children; },
    querySelectorAll(selector) {
      return this.children.flatMap(child => {
        const match = selector === "details.activity" && child.tag === "details" && child.className === "activity"
          || selector === "[data-activity-id]" && child.dataset?.activityId !== undefined;
        return [...(match ? [child] : []), ...(child.querySelectorAll?.(selector) ?? [])];
      });
    },
    querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; },
  };
}

function textOf(node) {
  if (typeof node === "string") return node;
  return node.textContent + node.children.map(textOf).join("");
}

const file = fs.readFileSync(process.env.BASELINE_APP ?? path.join(__dirname, "../parlor_room/web/messages/transcript-view.js"), "utf8");
const source = process.env.BASELINE_APP ? file.slice(file.indexOf("function isToolStep("), file.indexOf("function renderEvents(")) : file;
const part = source.replace(/^import .*;$/gm, "").replaceAll("export ", "");
assert.match(fs.readFileSync(path.join(__dirname, "../parlor_room/web/settings/settings.js"), "utf8"), /export const showToolSteps = false;/);
const sandbox = { document: { createElement: node }, textElement: node, active: { label: "Assistant" } };
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(__dirname, "../parlor_room/web/lib/markdown.js"), "utf8").replaceAll("export ", ""), sandbox);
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
  const { declarations } = require("./web_source.js");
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
  assert.equal(textOf(sentRow.children[0]), "Sent");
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
