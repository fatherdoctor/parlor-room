// A conversation too long to read, beside the statuses that already have their own words: the sentence in the row under
// the last message, the dot that is not green, the messages and the draft that stay on the page, and the reason Send
// gives. Every status, message and name here is invented; the sentences are the server's own (parlor_room/codex_adapter.py,
// parlor_room/sessions.py).
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const { declarations } = require("./web_source.js");

const TOO_LONG = "This conversation is too long to read. Start a new one.";

// The parts of the page that a status writes to: the row under the last message with its words, the dot in the top bar
// and the working line. `drawn` holds the size of the message list each time the list was put together again.
const drawn = [];
const elements = {
  "session-status": { dataset: {}, classList: { toggle() {} } },
  "session-status-text": {},
  "status-dot": { dataset: {} },
  "working-dots": {},
  "working-time": { hidden: true },
};
const events = {
  dataset: {}, lastElementChild: null, querySelectorAll: () => [],
  replaceChildren(...rows) { drawn.push(rows.length); },
};
const env = {
  element: id => elements[id], events,
  conversationHistory: { scrollHeight: 100, scrollTop: 0, clientHeight: 100 },
  setInterval(callback) { return 1; }, clearInterval() {},
};
vm.createContext(env);
// The working line of the status module reads the kind of an item, so the two functions that say it come first.
vm.runInContext(declarations(["isStep", "isToolStep"], fs.readFileSync(
  path.join(__dirname, "../parlor_room/web/messages/transcript-view.js"), "utf8")), env);
// The reason of Send comes from the composer; STALE_DRAFT stands beside it because that reason reads it. The two
// variables of the working clock stand in front, as in tests/test_turn_controls.js: `declarations` takes functions
// alone, and the clock of the status module reads them.
vm.runInContext("let workingClock = null; let workingSince = null;\n" + declarations(["sessionStatus",
  "showWorkingTime", "workSince", "showWork", "renderSessionStatus", "setSessionStatus", "sendBlockReason",
  "STALE_DRAFT"]), env);

// One row per status: [name, status, the kind, the words of the row, the reason Send gives].
const rows = [
  ["a conversation too long to read", TOO_LONG, "offline", TOO_LONG, TOO_LONG],
  ["a slow terminal", "Terminal status is slow.", "connecting", "Terminal status is slow.", "Terminal status is slow."],
  ["a slow provider", "Provider is slow.", "connecting", "Provider is slow.", "Provider is slow."],
  ["a provider that is down", "Provider unavailable", "offline", "Kite is unreachable", "Provider unavailable"],
  ["a healthy session", "Connected", "ready", "Ready for a message", ""],
];
for (const [name, status, kind, words, reason] of rows) {
  // A conversation on the page, a draft in the box and the generation that draft was typed in. A read that says no
  // conversation is live keeps all three (parlor_room/sessions.py), so none of them may go with the status.
  const messages = [{ id: 1, kind: "message", role: "user", text: "Go" },
    { id: 2, kind: "message", role: "assistant", text: "Looking" }];
  const state = { id: "kite", connection: "connected", status, generation: "one", draftGeneration: "one",
    draft: "A question about the file", canSend: status === "Connected", events: messages };
  const session = { id: "kite", label: "Kite", send: true };
  drawn.length = 0;
  env.renderSessionStatus(state, "Kite");
  assert.deepEqual(Array.from(env.sessionStatus(state, "Kite")), [kind, words], name);
  assert.equal(elements["session-status-text"].textContent, words, `${name}: the words of the row`);
  assert.equal(elements["status-dot"].dataset.state, kind, `${name}: the dot`);
  // The row under the last message shows while the connection is not live, and hides for a ready session.
  assert.equal(elements["session-status"].hidden, kind === "ready", `${name}: the row is visible or hidden`);
  assert.deepEqual(state.events, messages, `${name}: the messages stay`);
  assert.deepEqual(drawn, [], `${name}: the list of messages is not put together again`);
  assert.equal(state.draft, "A question about the file", `${name}: the draft stays in the box`);
  // The draft is not stale: its generation is the one of the conversation on the page, so Send gives the reason of the
  // status and not the stale word of composer/ui-composer.js. Another generation in the same state gives that word.
  const blocked = env.sendBlockReason(session, state, state.draft);
  assert.equal(blocked, reason, `${name}: the reason of Send`);
  assert.notEqual(blocked, env.sendBlockReason(session, { ...state, draftGeneration: "two" }, state.draft),
    `${name}: the draft is not called stale`);
  if (status === TOO_LONG) {
    // The plain words of the sentence, which is no word of a slow or down provider, and a dot that is not green.
    assert.ok(words.includes("too long to read"), `${name}: the sentence stands as the read wrote it`);
    assert.doesNotMatch(words, /unavailable|is unreachable/, `${name}: no word of another status`);
    assert.notEqual(elements["status-dot"].dataset.state, "ready", `${name}: the dot is not green`);
  }
}
console.log("A conversation too long to read keeps its words, its messages and its draft, and blocks Send the same way.");
