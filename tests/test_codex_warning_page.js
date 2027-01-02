// A Codex whose saved history cannot be read (parlor_room/codex_adapter.py) still takes messages. The page must say so in
// words that need no hover, and its dots must not be green.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { fakeDocument } = require("./test_device_prefs.js");
const { web } = require("./web_source.js");

globalThis.document = fakeDocument([["div", "list"], ["section", "history"], ["div", "events"], ["div", "session-status"],
  ["span", "session-status-text"], ["span", "status-dot"], ["span", "working-dots"], ["span", "working-time"]]);
// What the status of the conversation needs beyond the stand-in: text that can be set, a class switch and an empty list.
const part = id => document.getElementById(id);
Object.defineProperty(part("session-status-text"), "textContent", { value: "", writable: true });
let visuallyHidden;
part("session-status").classList = { toggle(name, hidden) {
  if (name === "visually-hidden") visuallyHidden = hidden;
} };
part("events").dataset.window = "older";
part("events").querySelectorAll = () => [];
const load = name => import(pathToFileURL(path.join(web, name)).href);

(async () => {
  const { html, render } = await load("vendor/preact-htm.js");
  const { SessionRow } = await load("sessions/chat-list.js");
  const { sessionStatus, setSessionStatus } = await load("messages/ui-messages.js");
  // The sentence comes from the adapter itself, so a change of it on one side alone fails here.
  const adapter = fs.readFileSync(path.join(__dirname, "../parlor_room/codex_adapter.py"), "utf8");
  const warning = adapter.match(/if unsupported:\s+result\["status"\] = "([^"]+)"/)?.[1];
  assert.ok(warning, "the adapter has a sentence for a version that it cannot read");

  const root = part("list");
  const drawnRow = (entry, state, current) => {
    render(html`<${SessionRow} entry=${entry} state=${state} current=${current} />`, root);
    const byClass = name => root.all(node => node.getAttribute?.("class") === name)[0];
    return { word: byClass("state-word").textContent, dot: byClass("status-dot").getAttribute("data-state") };
  };
  const warns = /not supported/i;
  // The status, whether a turn runs, the open approvals and Send; then the kind of every dot, and whether the page warns.
  for (const [name, status, working, pending, canSend, kind, warned] of [
    ["warning, idle", warning, false, 0, true, "offline", true],
    ["warning, view only", warning, false, 0, false, "offline", true],
    ["warning, open approval", warning, true, 1, true, "approval", true],
    ["warning, running turn", warning, true, 0, true, "working", true],
    ["supported again", "Connected", false, 0, true, "ready", false],
  ]) {
    const state = { connection: "connected", status, canSend, controls: { active: working }, pendingCount: pending };
    const summary = { status, working, pending, lastActivity: null, lastReply: null };
    const entry = { id: "kite", label: "Kite", provider: "codex" };
    for (const [place, row] of [["open chat", drawnRow(entry, state, true)],
      ["other chat", drawnRow({ ...entry, summary }, undefined, false)]]) {
      assert.equal(row.dot, kind, `${name}: dot of the ${place} in the list`);
      assert.equal(warns.test(row.word), warned, `${name}: the ${place} in the list says ${row.word}`);
      // A turn and an approval have the same color of dot, so only the word tells them apart.
      if (kind === "approval") assert.match(row.word, /approval/i, `${name}: the ${place} in the list`);
      if (kind === "working") assert.match(row.word, /working/i, `${name}: the ${place} in the list`);
    }
    setSessionStatus(...sessionStatus(state, entry.label));
    assert.equal(part("status-dot").dataset.state, kind, `${name}: dot of the top bar`);
    assert.equal(part("session-status").hidden, kind === "ready", `${name}: row under the last message`);
    if (warned) assert.equal(visuallyHidden, false, `${name}: warning is visible in older history`);
    assert.equal(part("session-status-text").textContent.startsWith(warning), warned, `${name}: words of that row`);
  }
  console.log("A Codex version that is not supported yet shows its warning, with no green dot.");
})().catch(error => { console.error(error); process.exitCode = 1; });
