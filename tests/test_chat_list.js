const assert = require("node:assert/strict");
const vm = require("node:vm");

class Node {
  constructor(tag, text = "", className = "") {
    this.tag = tag;
    this.textContent = text;
    this.className = className;
    this.children = [];
    this.dataset = {};
    this.attributes = {};
    this.listeners = {};
  }

  append(...children) {
    children.forEach(child => { child.parent = this; });
    this.children.push(...children);
  }

  remove() {
    const siblings = this.parent.children;
    siblings.splice(siblings.indexOf(this), 1);
  }

  setAttribute(name, value) { this.attributes[name] = value; }
  addEventListener(event, listener) { this.listeners[event] = listener; }
}

const { declarations } = require("./web_source.js");
const rail = new Node("nav");
const drawer = new Node("nav");
const sessions = [
  { id: "a", label: "Studio Planning", provider: "claude" },
  { id: "b", label: "Release Desk", provider: "codex",
    summary: { status: "Working", working: true, pending: 1, lastActivity: 1765754700 } },
  { id: "c", label: "Evening Review", provider: "gemini", summary: { status: "Provider unavailable" } },
  { id: "d", label: "Operations", provider: "claude", summary: { status: "The session is busy. Send from the terminal." } },
];
const activeState = { connection: "connected", status: "Connected", lastActivity: 1765754400 };
const states = new Map([["a", activeState]]);
let selected;
const env = {
  active: sessions[0],
  lists: [rail, drawer],
  sessions,
  states,
  document: { createElement: tag => new Node(tag) },
  textElement: (tag, text, className) => new Node(tag, text, className),
  selectSession: id => { selected = id; },
  rowClock: new Intl.DateTimeFormat("en-US", { timeZone: "UTC", hour: "numeric", minute: "2-digit" }),
  rowDate: new Intl.DateTimeFormat("en-US", { timeZone: "UTC", dateStyle: "medium", timeStyle: "short" }),
};
vm.createContext(env);
vm.runInContext(declarations(["chatStatusLabels", "updateSessionButtons", "renderSessions", "sessionStatus"]), env);
env.renderSessions();

for (const list of [rail, drawer]) {
  assert.deepEqual(list.children.map(button => button.children[0].children.map(node => node.textContent)),
    [["Studio Planning", "claude"], ["Release Desk", "codex"], ["Evening Review", "gemini"], ["Operations", "claude"]]);
  const [first, second, third, fourth] = list.children;
  assert.deepEqual([first, second, third, fourth].map(button => button.children[2].children[1].textContent),
    ["Connected", "Waiting for approval", "Unreachable", "Working"]);
  assert.deepEqual([first, second, third, fourth].map(button => button.children[2].children[0].dataset.state),
    ["ready", "approval", "offline", "working"]);
  assert.equal(first.children[1].dateTime, new Date(activeState.lastActivity * 1000).toISOString());
  assert.equal(second.children[1].dateTime, new Date(sessions[1].summary.lastActivity * 1000).toISOString());
  assert.equal(third.children[1].hidden, true);
  assert.equal(first.attributes["aria-current"], "true");
  second.listeners.click();
  assert.equal(selected, "b");
}

const first = rail.children[0];
activeState.connection = "stalled";
env.renderSessions();
assert.equal(rail.children[0], first);
assert.equal(first.children[2].children[1].textContent, "Unreachable");
activeState.connection = "connected";
activeState.pending = [{}];
env.renderSessions();
assert.equal(first.children[2].children[1].textContent, "Waiting for approval");
assert.equal(env.sessionStatus(activeState, "Studio Planning")[0], "approval");
env.sessions = [];
env.renderSessions();
assert.equal(rail.children.length + drawer.children.length, 0);
console.log("Chat list uses registered names, the shared status, last activity, and stable buttons.");
