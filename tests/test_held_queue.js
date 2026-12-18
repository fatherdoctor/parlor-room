// A message held by Parlor while a terminal session is busy: Send stays open and the queue shows Edit and Remove.
const assert = require("node:assert/strict");
const vm = require("node:vm");

const { appSource, declarations } = require("./web_source.js");

const file = appSource();
const canSendLine = file.split("\n").find(line => line.trim().startsWith("state.canSend = "));
assert.ok(canSendLine, "the snapshot handler sets canSend");
const queueItems = { dataset: {}, replaceChildren(...rows) { this.rows = rows; } };
const sendButton = {
  attrs: {}, dataset: {},
  setAttribute(name, value) { this.attrs[name] = String(value); },
  removeAttribute(name) { delete this.attrs[name]; },
  getAttribute(name) { return this.attrs[name] ?? null; },
};
const env = {
  sendButton, sendNowButton: {}, stopButton: {}, runButton: {}, queue: {}, queueCount: {}, queueItems,
  turnControls: {}, message: { value: "Next step", disabled: true },
  active: { id: "claude", label: "Claude", send: true, queuedInput: false },
  queueEditor: { showModal() { this.open = true; } }, queueEditText: {}, queueEditNotice: {},
  controlTurn(action, target) { env.controlled = [action, target]; },
  textElement: (tag, text) => ({
    tag, text, children: [], listeners: {},
    append(...nodes) { this.children.push(...nodes); },
    addEventListener(name, fn) { this.listeners[name] = fn; },
  }),
};
vm.createContext(env);
vm.runInContext(declarations(["STALE_DRAFT", "sendBlockReason", "logBlockReason", "syncComposer", "renderTurnControls", "queuedRow"]), env);

const state = { connection: "connected", generation: "g", draftGeneration: "g", sending: false };
env.states = new Map([["claude", state]]);
env.state = state;
for (const [snapshot, expected] of [
  [{ send: false, hold: true }, true],
  [{ send: false }, false],
  [{ send: true }, true],
]) {
  env.snapshot = snapshot;
  vm.runInContext(canSendLine, env);
  assert.equal(state.canSend, expected, JSON.stringify(snapshot));
}

env.snapshot = { send: false, hold: true };
vm.runInContext(canSendLine, env);
const entry = { token: "t".repeat(32), preview: "Held message", text: "Held message" };
state.controls = { active: true, queued: [entry.preview], entries: [entry], more: false, stop: null, run: null };
env.syncComposer();
assert.equal(env.sendButton.getAttribute("aria-disabled"), null, "a busy session with a Parlor queue still takes a message");
assert.equal(env.sendNowButton.hidden, true, "no Send now without a native mid-turn input");
assert.equal(env.message.placeholder, "Queue a message");
env.renderTurnControls(state);
assert.equal(env.sendButton.title, "Queue message");
assert.equal(env.stopButton.hidden, true);
assert.equal(env.queue.hidden, false);
assert.equal(env.queueCount.textContent, "1 queued");
const [row] = queueItems.rows;
assert.equal(row.text, "Held message");
const [actions] = row.children;
assert.deepEqual(actions.children.map(button => button.text), ["Edit", "Remove"]);
actions.children[1].listeners.click();
assert.equal(env.controlled[0], "delete");
assert.equal(env.controlled[1].token, entry.token);
console.log("A held message shows as queued with Edit and Remove, and Send stays open while busy.");
