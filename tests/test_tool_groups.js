const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function node(tag, textContent = "", className = "") {
  return {
    tag, textContent, className, dataset: {}, children: [], open: false, classList: { toggle() {} },
    setAttribute() {},
    append(...children) { this.children.push(...children); },
  };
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
const tools = Array.from({ length: 18 }, (_, id) => ({ id, kind: "tool", role: "system", text: "Example output", summary: "echo Example", timestamp: 1700000000, time_source: "received" }));
tools[5] = { ...tools[5], kind: "notice", text: "Tool failed" };
const message = { id: "message", kind: "message", role: "assistant", text: "Done." };
assert.equal(sandbox.eventRows([...tools, message], new Set()).length, 1);
vm.runInContext("showToolSteps = true", sandbox);
assert.equal(sandbox.eventRows([{ ...tools[0], summary: 'Command' }], new Set()).length, 0);
assert.equal(sandbox.eventRows([{ ...tools[0], text: 'Command' }], new Set()).length, 0);
assert.equal(sandbox.eventRows([{ ...tools[0], timestamp: null }], new Set()).length, 0);
assert.equal(sandbox.eventRows([{ ...tools[0], time_source: 'turn_start' }], new Set()).length, 0);
const rows = sandbox.eventRows([...tools, message, ...tools.slice(0, 2)], new Set());
assert.equal(rows.length, 3);
assert.equal(rows[0].open, false);
assert.equal(rows[0].children[0].children[1].textContent, "18 tool steps");
assert.equal(rows[0].children.length, 19);
assert.equal(rows[1].tag, "article");
assert.equal(rows[2].children[0].children[1].textContent, "2 tool steps");
assert.equal(sandbox.eventRows(tools, new Set(["group:0"]))[0].open, true);
console.log("Consecutive tool rows fold together without crossing a message.");

const turns = sandbox.eventRows([message, { role: "user", text: "Next" }, message, ...tools], new Set());
assert.equal(turns[0].dataset.currentTurn, "false");
assert.equal(turns[2].dataset.currentTurn, "true");
assert.equal(turns[3].dataset.currentTurn, "true");
assert.equal(turns[3].children[0].children[2].textContent, "Tool steps");
assert.equal(turns[3].children[0].children[2].className, "active-tool-label");
const css = require("./web_source.js").css();
assert.match(css, /\.events\[data-working="true"\] \.message\.assistant\[data-current-turn="true"\] \.reply-actions \{ visibility: hidden; \}/);
assert.match(css, /\.events\[data-working="true"\] \.activity-group\[data-current-turn="true"\] > summary > \.tool-count \{ display: none; \}/);
assert.match(css, /\.active-tool-label \{ display: none; \}/);
console.log("Current replies hide actions even before a tool group; active groups leave the count to the working row.");
