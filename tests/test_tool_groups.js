const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function node(tag, textContent = "", className = "") {
  return {
    tag, textContent, className, dataset: {}, children: [], open: false, classList: { add() {} },
    setAttribute() {},
    append(...children) { this.children.push(...children); },
  };
}

function textOf(node) {
  if (typeof node === "string") return node;
  return node.textContent + node.children.map(textOf).join("");
}

const file = fs.readFileSync(process.env.BASELINE_APP ?? path.join(__dirname, "../parlor_room/web/transcript-view.js"), "utf8");
const source = process.env.BASELINE_APP ? file.slice(file.indexOf("function isToolStep("), file.indexOf("function renderEvents(")) : file;
const part = source.replace(/^import .*;$/gm, "").replaceAll("export ", "");
assert.match(fs.readFileSync(path.join(__dirname, "../parlor_room/web/settings.js"), "utf8"), /export const showToolSteps = false;/);
const sandbox = { document: { createElement: node }, textElement: node, active: { label: "Assistant" } };
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(__dirname, "../parlor_room/web/markdown.js"), "utf8").replaceAll("export ", ""), sandbox);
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
assert.equal(rows[0].children[0].children[1].children[1].textContent, " · Ran 18 tool calls");
assert.equal(rows[0].children[1].children.length, 18);
assert.equal(rows[0].children[1].children[0].children[1].children[0].children[0].textContent, longOutput);
assert.equal(rows[1].tag, "article");
assert.equal(rows[2].children[0].children[1].children[1].textContent, " · Ran 2 tool calls");
assert.equal(rows[3].open, false);
assert.equal(rows[3].children[0].children[1].children[0].textContent, "Received a message from another session");
assert.equal(textOf(sandbox.eventRows([{ ...peer, direction: "sent" }])[0].children[0]),
  "Sent a message to another session");
assert.equal(textOf(rows[3].children[1]), "A message from another session.");
assert.equal(sandbox.eventRows(tools, new Map([["1", true]]))[0].open, true);
const pair = tools.slice(0, 2).map(item => ({ ...item, call_id: "same-call" }));
const disclosure = sandbox.eventRows(pair)[0];
assert.equal(disclosure.children[0].children[1].children[1].textContent, " · Ran 1 tool call");
assert.equal(disclosure.children[1].children.length, 2);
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
const css = require("./web_source.js").css();
assert.match(css, /\.events\[data-working="true"\] \.message\.assistant\[data-current-turn="true"\] \.reply-actions \{ visibility: hidden; \}/);
console.log("A peer row does not start a user turn or affect reply controls.");
