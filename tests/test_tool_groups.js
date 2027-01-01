const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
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
    addEventListener(name, fn) { (this.listeners ??= {})[name] = fn; },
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

// --- The chip below a reply, and the number of helpers in the working line. ---
const change = (path, added, removed) => ({ path, added, removed });
const toolCall = (id, name, more = {}) => ({ id, kind: "tool", role: "system", text: name, summary: name, call_id: id, timestamp: 1700000100, ...more });
const resultOf = (id, changes, more = {}) => ({ id: `${id}-result`, kind: "tool", role: "system", tool_result: true, call_id: id, text: "Done", changes, timestamp: 1700000101, ...more });
const answerOf = (id, more = {}) => ({ id, kind: "message", role: "assistant", text: "Done.", timestamp: 1700000102, ...more });
const askOf = (id, more = {}) => ({ id, kind: "message", role: "user", text: "Go", turn_boundary: true, timestamp: 1700000100, ...more });
const queuedOf = id => ({ id, kind: "message", role: "user", text: "And this too", timestamp: 1700000101 });
const progressOf = id => ({ id, kind: "notice", role: "system", text: "A helper is working", timestamp: 1700000101 });
const liveView = (events, more = {}) => ({ connection: "connected", status: "Working", controls: { active: true }, events, older: [], pending: [], ...more });
// The rows come from the vm context, whose arrays are of another realm: strict comparison needs plain data.
const plain = value => JSON.parse(JSON.stringify(value));
const chipsOf = (items, options) => plain([...sandbox.turnChips(items, options).values()]
  .map(chip => [chip.replyId, chip.added, chip.removed, chip.files.map(file => [file.path, file.added, file.removed])]));
const finishedTurn = [askOf("u1"), toolCall("c1", "Edit"), resultOf("c1", [change("src/notes/alpha.js", 140, 12)]), answerOf("r1", { duration_seconds: 42 })];
const peerAfter = { id: "peer", kind: "peer", role: "system", direction: "received", text: "Hi", timestamp: 1700000150 };

const web = path.join(__dirname, "../parlor_room/web");
const file = process.env.BASELINE_APP ? fs.readFileSync(process.env.BASELINE_APP, "utf8")
  : ["transcript-view.js", "activity.js", "receipt.js", "bubble.js", "row.js", "rows.js"].map(name => fs.readFileSync(path.join(web, "messages", name), "utf8")).join("\n");
const source = process.env.BASELINE_APP ? file.slice(file.indexOf("function isToolStep("), file.indexOf("function renderEvents(")) : file;
const part = source.replace(/^import .*;$/gm, "").replaceAll("export ", "");
assert.match(fs.readFileSync(path.join(web, "settings/settings.js"), "utf8"), /export const showToolSteps = false;/);
const sandbox = {
  document: { createElement: tag => node(tag), createTextNode: text => node("#text", String(text)) },
  textElement: node, active: { label: "Assistant" }, performance,
};
vm.createContext(sandbox);
// The vendored module as a script: its exports become globals of the context, as the imports are in the page.
vm.runInContext(`(() => {${fs.readFileSync(path.join(web, "vendor/preact-htm.js"), "utf8").replace(/export\s*\{([^}]*)\};?\s*$/,
  (_, names) => `Object.assign(globalThis, {${names.replace(/(\w+) as (\w+)/g, "$2: $1")}});`)}})();`, sandbox);
vm.runInContext(fs.readFileSync(path.join(web, "vendor/marked.umd.js"), "utf8"), sandbox);
vm.runInContext(fs.readFileSync(path.join(web, "lib/markdown.js"), "utf8").replace(/^import .*;$/gm, "").replaceAll("export ", ""), sandbox);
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
assert.equal(lineOf(rows[0]), "1 failed · ran 18 tools");
assert.equal(rows[0].children[1].children.length, 18);
assert.equal(rows[0].children[1].children[0].children[1].children[0].children[0].textContent, longOutput);
assert.equal(rows[1].tag, "article");
assert.equal(lineOf(rows[2]), "Ran 2 tools · got 1 message");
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
assert.equal(lineOf(sentRows[0]), "1 failed · sent 1 message", "the result is no tool of its own");
assert.equal(sentRows[0].children[1].children[1].dataset.activityId, "result");
assert.match(textOf(sentRows[0].children[1].children[1]), /Result with \*\*literal\*\* markup\.\nFinal line\./);
assert.equal(sentRows[2].children[1].children[0].dataset.activityId, "unrelated");
assert.equal(sandbox.eventRows([sent, message, result]).length, 2, "a result that stands above leaves no empty line");
assert.equal(lineOf(sandbox.eventRows([sent, result, { ...result, id: "duplicate" }])[0]), "1 failed · ran 1 tool · sent 1");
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
  "Ran 2 tools · sent 1 · got 2 · 1 note · 40s");
assert.equal(lineOf(sandbox.eventRows([ask, ...busy, reply("r", at + 40, { duration_seconds: 41.4 })])[1]).split(" · ").at(-1), "41s", "the time of the turn");
assert.equal(lineOf(sandbox.eventRows([ask, note])[1]), "[Request interrupted by user]", "a notice alone says what it is");
const longAgo = reply("old", at - 9000, { duration_seconds: 5 });
assert.equal(lineOf(sandbox.eventRows([longAgo, step("a", "Bash", at), reply("r", at + 6)])[1]), "Ran 1 tool · 6s", "a pause is no work");
assert.equal(lineOf(sandbox.eventRows([reply("old", at - 9000), from("received"), reply("r", at + 10)])[1]), "Got 1 message · 2s");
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
  assert.equal(lineOf(sandbox.events.lastElementChild), "Ran 2 tools · got 1 message", "new steps join the last line");
  assert.equal(sandbox.events.lastElementChild.open, true, "and it stays open");
  assert.equal(sandbox.events.children[1], answer, "no other row is built again");

  const sentRow = sandbox.eventRows([{ id: "sent-1", role: "user", text: "Immediate copy", sent: true }])[0];
  assert.equal(sentRow.className, "message user sent");
  assert.equal(sentRow.dataset.sent, "true");
  assert.deepEqual(sentRow.children.slice(0, 2).map(textOf), ["Immediate copy", "Sent"], "the mark follows the text");
  assert.equal(sentRow.dataset.rawText, "Immediate copy");

  // An append moves the chip with its group, so it cannot stay under an old reply.
  state.connection = "connected";
  state.status = "Connected";
  const moved = [askOf("ua"), toolCall("e1", "Edit"), resultOf("e1", [change("a.js", 4, 1)]), answerOf("ra")];
  state.events = moved;
  sandbox.renderEvents(state);
  const chipRow = () => sandbox.events.children.find(row => row.className === "turn-diff");
  assert.equal(chipRow()?.dataset.replyId, "ra", "the chip stands below the last reply");
  state.events = [...moved, answerOf("rb")];
  sandbox.renderEvents(state);
  assert.equal(chipRow()?.dataset.replyId, "rb", "a new reply takes the chip with it");
  assert.equal(sandbox.events.children.filter(row => row.className === "turn-diff").length, 1, "one chip only");
  console.log("An append moves the chip to the final reply of its group.");

  // sameTranscriptEvent compares the optional diff list by value as it compares pictures: a snapshot that rebuilds a
  // row's changes with the same content still takes the append path, so the rows already drawn stay.
  const valueTurn = [askOf("v1"), toolCall("v1e", "Edit"), resultOf("v1e", [change("v.js", 3, 1)]), answerOf("v1r"),
    askOf("v2"), answerOf("v2r")];
  state.events = valueTurn;
  sandbox.renderEvents(state);
  const drawnBefore = sandbox.events.children.slice();
  assert.ok(drawnBefore.some(row => row.className === "turn-diff"), "the first turn shows its chip");
  const rebuilt = valueTurn.map(item => item.id === "v1e-result" ? { ...item, changes: [...item.changes] } : item);
  state.events = [...rebuilt, answerOf("v3")];
  sandbox.renderEvents(state);
  assert.equal(sandbox.events.children[0], drawnBefore[0], "a diff rebuilt by value keeps the append path");
  assert.equal(sandbox.events.children.length, drawnBefore.length + 1, "only the new row is built");
  console.log("A diff list compared by value keeps an append on the append path.");

  // The same rows with another status: the chip and the number of helpers follow it.
  const show = change => { Object.assign(state, change); sandbox.renderEvents(state); };
  show({ events: moved, status: "Working" });
  assert.equal(chipRow(), undefined, "no proof that the turn is over");
  show({ status: "Connected" });
  assert.equal(chipRow()?.dataset.replyId, "ra", "the status alone brings the chip");
  show({ pending: [{ id: "one" }] });
  assert.equal(chipRow(), undefined, "an approval takes it away");
  show({ pending: [], events: [askOf("h"), toolCall("h1", "Task")] });
  show({ status: "Working" });
  assert.ok(nowOf(sandbox.events.lastElementChild).endsWith("1 helper call running"), "the status alone brings the number");
  // The result of the last edit comes after the reply.
  const late = [askOf("l"), answerOf("lr"), toolCall("l1", "Edit")];
  show({ status: "Connected", events: late });
  show({ events: [...late, resultOf("l1", [change("l.js", 2, 0)])] });
  assert.equal(sandbox.events.children[2].dataset.replyId, "lr", "a late result brings the chip to the reply before it");
  // A message of the outbox ends no turn.
  show({ connection: "stalled", events: finishedTurn, outbox: [{ id: "sent-1", text: "Next", delivery: "sent", line: "", pictures: [] }] });
  assert.equal(chipRow(), undefined, "the finished turn is still the latest one");
  show({ connection: "connected" });
  assert.equal(chipRow()?.dataset.replyId, "r1");
  console.log("The chip and the number follow the status, a late result and the confirmed rows alone.");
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
assert.equal(turns[2].children.some(child => child.className === "message-actions"), false);
console.log("A peer row does not start a user turn. A reply has no buttons.");

// --- The chip below a reply, and the number of helpers in the working line: the fixtures stand above. ---
if (!process.env.BASELINE_APP) {
// A picture that a command of Codex showed, and one that Codex made. The first has its command in the same row.
const command = "parlor-room show shelf.png '<b>The shelf</b>'";
const pictureRow = more => ({ kind: "picture", role: "system", timestamp: at, pictures: [{ width: 4, height: 3, removed: true }], ...more });
const pictureRows = sandbox.eventRows([pictureRow({ id: "call-1", text: "The shelf", summary: "Command", step: command }),
  pictureRow({ id: "made-1", text: "" })]);
assert.deepEqual(plain(pictureRows.map(row => row.dataset.messageId)), ["call-1", "made-1"], "each picture has one row");
const [withCommand, alone] = pictureRows.map(row => row.children[0].children);
const fold = withCommand.find(child => child.tag === "details");
assert.deepEqual(withCommand.slice(0, 2).map(textOf), ["Picture removed", "The shelf"]);
assert.ok(fold && !fold.open, "the command is folded");
assert.deepEqual(plain(fold.children.map(textOf)), ["Command", command], "the command is text");
assert.equal(alone.some(child => child.tag === "details"), false, "a made picture has no command");
console.log("A shown picture has its caption and its folded command in one row.");

const chipCases = [
  ["one reply, one chip, both sides", finishedTurn, { latest: true }, [["r1", 140, 12, [["src/notes/alpha.js", 140, 12]]]]],
  ["a side of zero is left out", [askOf("u1"), toolCall("c1", "Write"), resultOf("c1", [change("a.js", 5, 0)]), answerOf("r1")], { latest: true },
    [["r1", 5, 0, [["a.js", 5, 0]]]]],
  ["the same path twice is one row with the sums", [askOf("u1"), toolCall("c1", "Edit"), resultOf("c1", [change("src/a.js", 10, 2)]),
    toolCall("c2", "Edit"), resultOf("c2", [change("src/a.js", 5, 3)]), answerOf("r1")], { latest: true }, [["r1", 15, 5, [["src/a.js", 15, 5]]]]],
  ["a queued Claude prompt does not split a group", [askOf("u1"), toolCall("c1", "Edit"), resultOf("c1", [change("a.js", 3, 1)]),
    queuedOf("q1"), toolCall("c2", "Read"), answerOf("r1")], { latest: true }, [["r1", 3, 1, [["a.js", 3, 1]]]]],
  ["a peer turn after completion has no proven start", [askOf("u1"), toolCall("c1", "Edit"), resultOf("c1", [change("a.js", 1, 1)]),
    answerOf("r1", { duration_seconds: 8 }), peerAfter, toolCall("c2", "Edit"), resultOf("c2", [change("b.js", 2, 0)]), answerOf("r2")],
    { latest: true }, [["r1", 1, 1, [["a.js", 1, 1]]]]],
  ["an assistant progress bubble after a recorded duration stays in the group", [...finishedTurn,
    answerOf("progress")], { latest: true }, [["progress", 140, 12, [["src/notes/alpha.js", 140, 12]]]]],
  ["a progress notice after a recorded duration leaves the group gated by the live view",
    [...finishedTurn, progressOf("notice")], { latest: false }, []],
  ["a prompt boundary proves the start even with earlier history", finishedTurn, { clipped: true, latest: true },
    [["r1", 140, 12, [["src/notes/alpha.js", 140, 12]]]]],
  ["a step that says its diff is unavailable leaves no chip", [askOf("u1"), toolCall("c1", "Edit", { diff_unavailable: true }),
    resultOf("c1", [change("a.js", 1, 0)]), answerOf("r1")], { latest: true }, []],
  ["a clipped start leaves no chip until Load earlier supplies it", [toolCall("c1", "Edit"), resultOf("c1", [change("a.js", 1, 0)]), answerOf("r1"),
    askOf("u2"), toolCall("c2", "Edit"), resultOf("c2", [change("b.js", 2, 1)]), answerOf("r2")], { clipped: true, latest: true },
    [["r2", 2, 1, [["b.js", 2, 1]]]]],
  ["an unproven start without earlier history leaves no partial chip", [toolCall("c1", "Edit"), resultOf("c1", [change("a.js", 1, 0)]), answerOf("r1")],
    { clipped: false, latest: true }, []],
  ["an edit whose result is lost leaves the count unknown, beside a counted one", [askOf("u1"), toolCall("c1", "Edit"),
    resultOf("c1", [change("a.js", 9, 1)]), toolCall("c2", "Write"), answerOf("r1")], { latest: true }, []],
  ["a failed result answers the call", [askOf("u1"), toolCall("c1", "Edit"), resultOf("c1", [change("a.js", 9, 1)]),
    toolCall("c2", "Write"), resultOf("c2", undefined, { failed: true }), answerOf("r1")], { latest: true }, [["r1", 9, 1, [["a.js", 9, 1]]]]],
  ["an unsupported provider has no chip", [{ id: "u1", kind: "message", role: "user", text: "Go" }, toolCall("c1", "Bash"), answerOf("r1")], { latest: true }, []],
  ["a turn without a reply shows no chip", [askOf("u1"), toolCall("c1", "Edit"), resultOf("c1", [change("a.js", 1, 0)])], { latest: true }, []],
];
for (const [name, items, options, wanted] of chipCases) assert.deepEqual(chipsOf(items, options), wanted, name);
console.log("The chip sums the files of a proven finished group, and a lost result or a clipped start leaves it out.");

// The view gates the chip of the last group alone: an earlier proven group shows its chip even when eventRows has no
// view at all, while the last group waits for one.
const twoTurns = [askOf("w1"), toolCall("we1", "Edit"), resultOf("we1", [change("w.js", 6, 2)]), answerOf("wr1"),
  askOf("w2"), toolCall("wf1", "Edit"), resultOf("wf1", [change("x.js", 1, 0)]), answerOf("wr2")];
const viewless = sandbox.eventRows(twoTurns);
assert.equal(viewless.filter(row => row.className === "turn-diff").length, 1, "only the earlier group shows a chip");
assert.equal(viewless[3].dataset.replyId, "wr1", "the chip stands below the first turn's reply");

// A file of a group with no line changed shows its path alone, without a trailing space.
const mixedTurn = [askOf("m1"), toolCall("m1e", "Edit"), resultOf("m1e", [change("a.js", 5, 0), change("b.js", 0, 0)]), answerOf("m1r")];
const mixedChip = sandbox.eventRows(mixedTurn, new Map(), 0, { connection: "connected", status: "Connected", events: mixedTurn, older: [] })
  .find(row => row.className === "turn-diff");
assert.deepEqual(mixedChip.children.find(child => child.className === "diff-body").children.map(textOf),
  ["a.js +5", "b.js"], "a file of zero shows its path alone");

// Codex names its turns: the groups split at the IDs, across user messages.
const codexTurn = [
  { id: "u1", kind: "message", role: "user", text: "Go", turn_id: "t1", timestamp: 1700000100 },
  toolCall("c1", "Edit", { turn_id: "t1" }), resultOf("c1", [change("a.js", 7, 3)]), answerOf("r1", { turn_id: "t1" }),
  { id: "u2", kind: "message", role: "user", text: "More", turn_id: "t2", timestamp: 1700000200 },
  toolCall("c2", "Edit", { turn_id: "t2" }), resultOf("c2", [change("b.js", 2, 2)]), answerOf("r2", { turn_id: "t2" }),
];
assert.deepEqual(plain(sandbox.turnStarts(codexTurn)), [0, 4], "a new turn ID starts a group");
assert.deepEqual(chipsOf(codexTurn, { latest: true }).map(chip => chip[0]), ["r1", "r2"], "each Codex turn shows its own chip");
assert.deepEqual(chipsOf(codexTurn, { clipped: true, latest: true }).map(chip => chip[0]), ["r2"],
  "a clipped Codex start omits the first turn until Load earlier");
const codexWithGap = [...codexTurn.slice(0, 4), progressOf("gap"), ...codexTurn.slice(4)];
assert.deepEqual(plain(sandbox.turnStarts(codexWithGap)), [0, 5], "a row without a turn ID does not join two Codex turns");

// The last group shows its chip only while the view is live and one of two proofs says the turn is over.
const noProof = [askOf("u1"), toolCall("c1", "Edit"), resultOf("c1", [change("a.js", 1, 0)]), answerOf("r1")];
const liveCases = [
  ["the status alone proves it", { connection: "connected", status: "Connected" }, finishedTurn, true],
  ["a recorded duration with no work after it proves it", { connection: "connected", status: "Working" }, finishedTurn, true],
  ["work after the reply leaves it unproven", { connection: "connected", status: "Working" },
    [...finishedTurn, toolCall("c2", "Read")], false],
  ["a view-only message alone is no proof", { connection: "connected", status: "Working" }, noProof, false],
  ["nothing shows while an approval waits", { connection: "connected", status: "Connected", pending: [{ id: "one" }] }, finishedTurn, false],
  ["a stalled view shows nothing", { connection: "stalled", status: "Connected" }, finishedTurn, false],
];
for (const [name, view, items, wanted] of liveCases) {
  assert.equal(sandbox.turnLive(view, items, sandbox.turnStarts(items).at(-1)), wanted, name);
}
console.log("The chip of the last group waits for a live view and a proof that the turn is over.");

// The number of helpers in the working line, from the proven start of the current turn.
const helperTurn = [askOf("u1"), toolCall("t1", "Task"), progressOf("p1"), toolCall("t2", "Agent")];
const countCases = [
  ["two helpers across a progress bubble", helperTurn, 2, {}],
  ["one helper", helperTurn.slice(0, 2), 1, {}],
  ["duplicate IDs count once", [askOf("u1"), toolCall("t1", "Task"), { ...toolCall("t9", "Agent"), call_id: "t1" }], 1, {}],
  ["a failed result closes the call", [askOf("u1"), toolCall("t1", "Task"), resultOf("t1", undefined, { failed: true }), toolCall("t2", "Agent")], 1, {}],
  ["a completed helper stays out", [askOf("u1"), toolCall("t1", "Task"), resultOf("t1")], 0, {}],
  ["the name-only call form counts", [askOf("u1"), { id: "n1", kind: "tool", role: "system", text: "Task", call_id: "n1", timestamp: 1700000101 }], 1, {}],
  ["a tool of an MCP server is no helper", [askOf("u1"), toolCall("t1", "mcp__board__Task")], 0, {}],
  ["a clipped turn has no count", helperTurn.slice(1), 0, { earlier: true }],
  ["a visible prompt boundary proves the start even with earlier history", helperTurn, 2, { earlier: true }],
  ["an unproven start without earlier history has no count", [toolCall("t1", "Task")], 0, {}],
  ["work following completion without a prompt has no proven start",
    [...finishedTurn, answerOf("progress"), toolCall("t1", "Task")], 0, {}],
  ["a row ID cannot stand in for a call ID", [askOf("u1"), toolCall("t1", "Task", { call_id: undefined })], 0, {}],
  ["an unsupported provider has no count", [{ id: "u1", kind: "message", role: "user", text: "Go" }, toolCall("t1", "Task")], 0, {}],
  ["a Codex turn has no helper count", [{ id: "u1", kind: "message", role: "user", text: "Go", turn_id: "t1" }, toolCall("t1", "Task", { turn_id: "t1" })], 0, {}],
  ["a proven start counts after a clip", [toolCall("t1", "Task"), askOf("u2"), toolCall("t2", "Agent")], 1, { earlier: true }],
  ["a stalled view has no count", helperTurn, 0, { connection: "stalled" }],
  ["an approval has no count", helperTurn, 0, { pending: [{ id: "one", summary: "Run it?" }] }],
  ["a finished turn has no count", helperTurn, 0, { status: "Connected", controls: null }],
  ["a recorded completion stops the count before the working status changes",
    [...helperTurn, answerOf("r1", { duration_seconds: 8 })], 0, {}],
];
for (const [name, events, wanted, more] of countCases) {
  assert.equal(sandbox.helperCount(liveView(events, more)), wanted, name);
}
console.log("The working line counts the helper calls that run now, and a clipped or finished view has no number.");

// The words on the live line of steps, and the chip below a reply as the page draws them.
const helperRows = sandbox.eventRows(helperTurn, new Map(), 0, liveView(helperTurn));
assert.ok(nowOf(helperRows.at(-1)).endsWith("2 helper calls running"), nowOf(helperRows.at(-1)));
const oneHelper = helperTurn.slice(0, 2);
assert.ok(nowOf(sandbox.eventRows(oneHelper, new Map(), 0, liveView(oneHelper)).at(-1)).endsWith("1 helper call running"), "one helper");
const idle = sandbox.eventRows(helperTurn, new Map(), 0, liveView(helperTurn, { status: "Connected", controls: null }));
assert.equal(/helper/.test(nowOf(idle.at(-1))), false, "a finished state has no number");
// The same words for a screen reader, on a line that is shortened for the eye.
const heardTurn = [askOf("u1"), toolCall("t1", "Task"),
  { id: "s1", kind: "peer", role: "system", direction: "sent", text: "Hi", call_id: "s1", timestamp: 1700000101 },
  toolCall("t2", "Agent"), { id: "g1", kind: "peer", role: "system", direction: "received", text: "Hello", timestamp: 1700000102 },
  progressOf("p1")];
const heard = sandbox.eventRows(heardTurn, new Map(), 0, liveView(heardTurn)).at(-1)
  .children[0].children.find(child => child.className?.includes("heard-now"));
assert.ok(heard && textOf(heard).endsWith("2 helper calls running"), "the screen reader hears the same number");

const chipView = { connection: "connected", status: "Connected", events: finishedTurn, older: [] };
const drawn = sandbox.eventRows(finishedTurn, new Map(), 0, chipView);
const chip = drawn.find(row => row.className === "turn-diff");
assert.ok(chip, "the chip stands below the last reply");
assert.equal(chip.dataset.replyId, "r1");
assert.equal(chip.children.find(child => child.tag === "summary").children.filter(child => child.className === "row-meta activity-done")
  .map(textOf).join(" "), "Diff +140 −12");
const chipBody = chip.children.find(child => child.className === "diff-body");
assert.equal(chipBody.children.length, 1);
assert.equal(textOf(chipBody.children[0]), "notes/alpha.js +140 −12", "the last two parts of the path, with its two numbers");
// A chip that the reader opened stays open when it is drawn again.
chip.open = true;
chip.listeners.toggle();
assert.equal(sandbox.eventRows(finishedTurn, new Map(), 0, chipView).find(row => row.className === "turn-diff").open, true);
const zeroTurn = [askOf("u1"), toolCall("c1", "Write"), resultOf("c1", [change("a.js", 5, 0)]), answerOf("r1")];
const zeroChip = sandbox.eventRows(zeroTurn, new Map(), 0, { connection: "connected", status: "Connected", events: zeroTurn, older: [] })
  .find(row => row.className === "turn-diff");
assert.equal(zeroChip.children.find(child => child.tag === "summary").children.filter(child => child.className === "row-meta activity-done")
  .map(textOf).join(" "), "Diff +5", "a side of zero is left out");
const hasChip = rows => rows.some(row => row.className === "turn-diff");
const viewOnly = [askOf("u1"), answerOf("r1", { duration_seconds: 3 })];
assert.equal(hasChip(sandbox.eventRows(viewOnly, new Map(), 0, { connection: "connected", status: "Connected", events: viewOnly, older: [] })), false,
  "a view-only turn shows no chip");
assert.equal(hasChip(sandbox.eventRows(noProof, new Map(), 0, liveView(noProof))), false,
  "a working turn without a proof shows no chip");
console.log("The chip is plain text under the reply, and the working line names the helpers that run.");

// The page loads these modules as ES modules, so the names the rows use must come from their own imports. The vm
// above strips the imports and cannot see a removed one. Draw once with the real modules: a missing import throws.
;(async () => {
  globalThis.document = { createElement: tag => node(tag), createTextNode: text => node("#text", String(text)) };
  const { eventRows: drawnRows } = await import(pathToFileURL(path.join(web, "messages/rows.js")).href);
  const moduleChip = drawnRows(finishedTurn, new Map(), 0, { connection: "connected", status: "Connected", events: finishedTurn, older: [] })
    .find(row => row.className.split(" ").includes("turn-diff"));
  assert.ok(moduleChip, "the chip stands below the last reply");
  assert.equal(moduleChip.dataset.replyId, "r1");
  const moduleNow = nowOf(drawnRows(helperTurn, new Map(), 0, liveView(helperTurn)).at(-1));
  assert.ok(moduleNow.endsWith("2 helper calls running"), moduleNow);
  console.log("The real ES modules draw the chip and the helper count: their imports carry the names the rows use.");
})().catch(error => { console.error(error); process.exitCode = 1; });

// The same for the conversation module: renderSessionStatus reads the helper count and the last bubble of the turn,
// and renderEvents reads the turns of the previous rows when a row is appended. A removed import throws on the call.
;(async () => {
  const byId = new Map();
  const stand = id => {
    const result = node(id);
    result.classList.toggle = () => {};
    result.scrollHeight = 0;
    result.scrollTop = 0;
    result.clientHeight = 0;
    return result;
  };
  globalThis.document = {
    getElementById: id => {
      if (!byId.has(id)) byId.set(id, stand(id));
      return byId.get(id);
    },
    createElement: tag => node(tag),
    createTextNode: text => node("#text", String(text)),
  };
  const { renderEvents: drawEvents, renderSessionStatus: drawStatus } =
    await import(pathToFileURL(path.join(web, "messages/ui-messages.js")).href);
  drawStatus({ connection: "connected", status: "Working", controls: { active: true },
    events: [askOf("u1"), toolCall("t1", "Task")], older: [] }, "Codex");
  assert.equal(byId.get("session-status-text").textContent, "Working · 1 helper call running",
    "the fallback counts the open helper");
  // The last reply records no duration, so the turn is still open: an appended reply joins the same group and takes
  // the chip with it. A reply with a recorded duration ends the group instead, and a new turn with no change shows no
  // chip of its own; the vm cases above cover that split.
  const openTurn = [askOf("u1"), toolCall("c1", "Edit"), resultOf("c1", [change("src/notes/alpha.js", 140, 12)]), answerOf("r1")];
  const turn = { connection: "connected", status: "Connected", events: [...openTurn], older: [] };
  drawEvents(turn);
  turn.events.push(answerOf("r2"));
  drawEvents(turn);
  const chip = byId.get("events").children.find(row => row.className.split(" ").includes("turn-diff"));
  assert.ok(chip, "the chip stands below the last reply");
  assert.equal(chip.dataset.replyId, "r2", "the appended reply takes the chip with it");
  // A stall hides the latest-turn chip through renderSessionStatus, and reconnecting brings it back.
  turn.connection = "stalled";
  drawStatus(turn, "Claude");
  assert.equal(byId.get("events").children.some(row => row.className.split(" ").includes("turn-diff")), false,
    "a stall hides the latest-turn chip");
  turn.connection = "connected";
  drawStatus(turn, "Claude");
  assert.equal(byId.get("events").children.find(row => row.className.split(" ").includes("turn-diff"))?.dataset.replyId, "r2",
    "reconnecting brings the chip back");
  console.log("The real ES modules of the conversation count the helpers and move the chip with the group.");
})().catch(error => { console.error(error); process.exitCode = 1; });
}
