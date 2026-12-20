const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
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

  replaceChildren(...children) {
    this.children = [];
    this.append(...children);
  }

  setAttribute(name, value) { this.attributes[name] = value; }
  addEventListener(event, listener) { this.listeners[event] = listener; }
}

const { css, declarations, web } = require("./web_source.js");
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
const linkSections = { "quick-links": new Node("nav"), "mobile-quick-links": new Node("nav") };
const env = {
  quickLinks: [],
  shownQuickLinks: null,
  element: id => linkSections[id],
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
vm.runInContext(declarations(["chatStatusLabels", "updateSessionButtons", "renderQuickLinks", "renderSessions",
  "sessionStatus", "validSessions", "newSessionState", "loadSessions"]), env);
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

// Quick links: hidden while empty, drawn in both menus from the first answer, and opened outside the app.
const sections = Object.values(linkSections);
for (const section of sections) {
  assert.equal(section.hidden, true);
  assert.equal(section.children.length, 0);
}
Object.assign(env, {
  applySiteDisplay() {}, showNoSessions() {}, setInterval() {}, refreshSessionSummaries() {}, onHistoryChange() {},
  window: { addEventListener() {}, removeEventListener() {} },
});
env.loadSessions({ sessions: [], site: { links: [
  { label: "Team handbook", url: "https://handbook.example.com/" },
  { label: "<b>Builds</b>", url: "http://builds.example.com/status" },
] } });
for (const section of sections) {
  assert.equal(section.hidden, false);
  const [heading, ...links] = section.children;
  assert.deepEqual([heading.tag, heading.textContent], ["h2", "Links"]);
  assert.deepEqual(links.map(link => [link.tag, link.textContent, link.href, link.target, link.rel]), [
    ["a", "Team handbook", "https://handbook.example.com/", "_blank", "noopener noreferrer"],
    ["a", "<b>Builds</b>", "http://builds.example.com/status", "_blank", "noopener noreferrer"],
  ]);
}
const firstLink = sections[0].children[1];
env.renderSessions();
assert.equal(sections[0].children[1], firstLink, "a session refresh keeps the links and their focus");
for (const site of [{ links: [] }, {}, undefined]) {
  env.quickLinks = [{ label: "Old", url: "https://old.example.com/" }];
  env.renderSessions();
  assert.equal(sections[0].hidden, false);
  env.loadSessions({ sessions: [], site });
  for (const section of sections) {
    assert.equal(section.hidden, true);
    assert.equal(section.children.length, 0);
  }
}

// Menu button markup and CSS replace the back arrow and support a collapsible desktop rail.
const html = fs.readFileSync(path.join(web, "index.html"), "utf8");
assert.match(html, /id="session-list"><\/nav>\s*<nav [^>]*id="quick-links"[^>]* hidden><\/nav>\s*<\/aside>/);
assert.match(html, /id="mobile-session-list"><\/nav>\s*<nav [^>]*id="mobile-quick-links"[^>]* hidden><\/nav>\s*<\/div>\s*<\/dialog>/);
assert.match(html, /<aside class="rail" id="session-rail">/);
assert.match(html, /id="open-sessions"[^>]*aria-expanded="false"[^>]*><span class="menu-bars"/);
assert.doesNotMatch(html, /back-arrow/);
assert.doesNotMatch(html, /mobile-menu/);
assert.match(html, /<dialog id="session-drawer"[^>]*>\s*<div class="drawer-panel">/);

const styles = css();
assert.match(styles, /\.menu-bars\b/);
assert.doesNotMatch(styles, /\.back-arrow\b/);
assert.doesNotMatch(styles, /\.mobile-menu\b/);
assert.match(styles, /\.workspace:has\(>\s*\.rail\[hidden\]\)/);

function makeEventTarget() {
  const listeners = new Map();
  return {
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatch(type, event = {}) {
      for (const fn of listeners.get(type) ?? []) fn(event);
    },
  };
}

function makeChatListEnv({ mobile }) {
  const body = { tag: "body" };
  let activeElement = body;
  let openDialog = false;
  let refreshes = 0;

  const makeControl = (name, extra = {}) => Object.assign(makeEventTarget(), {
    name,
    isConnected: true,
    attributes: {},
    setAttribute(key, value) { this.attributes[key] = value; },
    removeAttribute(key) { delete this.attributes[key]; },
    focus() { activeElement = this; },
  }, extra);

  const sessionsButton = makeControl("open-sessions");
  const railChild = makeControl("rail-session");
  const drawerPanel = makeControl("drawer-panel");
  const drawerClose = makeControl("drawer-close");

  const sessionRail = Object.assign(makeEventTarget(), {
    hidden: false,
    contains: node => node === sessionRail || node === railChild,
  });

  const sessionDrawer = Object.assign(makeEventTarget(), {
    open: false,
    contains: node => node === sessionDrawer || node === drawerPanel || node === drawerClose,
    showModal() {
      this.open = true;
      openDialog = true;
      activeElement = drawerClose;
    },
    close() {
      if (!this.open) return;
      this.open = false;
      openDialog = false;
      this.dispatch("close");
    },
  });

  const media = Object.assign(makeEventTarget(), { matches: mobile });
  const doc = {
    ...makeEventTarget(),
    body,
    get activeElement() { return activeElement; },
    set activeElement(node) { activeElement = node; },
    querySelector: selector => selector === "dialog[open]" && openDialog ? sessionDrawer : null,
  };

  const chatEnv = {
    window: { matchMedia: query => (assert.equal(query, "(max-width: 44rem)"), media) },
    document: doc,
    drawer: sessionDrawer,
    rail: sessionRail,
    sessionsButton,
    refreshSessionSummaries: () => { refreshes += 1; },
  };
  vm.createContext(chatEnv);
  vm.runInContext(declarations(["initSessionDrawer"]), chatEnv);
  chatEnv.initSessionDrawer();

  return {
    sessionsButton, rail: sessionRail, railChild, drawer: sessionDrawer, drawerPanel, drawerClose, media, doc, body,
    setOpenDialog: value => { openDialog = value; },
    refreshes: () => refreshes,
  };
}

// Mobile: open via menu button, ignore inside taps/drags, close on outside tap/click, restore focus, sync aria-expanded.
{
  const m = makeChatListEnv({ mobile: true });
  assert.equal(m.sessionsButton.attributes["aria-expanded"], "false");
  assert.equal(m.sessionsButton.attributes["aria-controls"], "session-drawer");
  assert.equal(m.sessionsButton.attributes["aria-haspopup"], "dialog");

  m.sessionsButton.focus();
  m.sessionsButton.dispatch("click");
  assert.equal(m.drawer.open, true);
  assert.equal(m.sessionsButton.attributes["aria-expanded"], "true");
  assert.equal(m.doc.activeElement, m.drawerClose);
  assert.equal(m.refreshes(), 1);

  m.drawer.dispatch("pointerdown", { target: m.drawerPanel });
  m.drawer.dispatch("click", { target: m.drawerPanel });
  assert.equal(m.drawer.open, true);
  assert.equal(m.sessionsButton.attributes["aria-expanded"], "true");

  m.drawer.dispatch("pointerdown", { target: m.drawerPanel });
  m.drawer.dispatch("click", { target: m.drawer });
  assert.equal(m.drawer.open, true);

  m.drawer.dispatch("pointerdown", { target: m.drawer });
  m.drawer.dispatch("click", { target: m.drawer });
  assert.equal(m.drawer.open, false);
  assert.equal(m.sessionsButton.attributes["aria-expanded"], "false");
  assert.equal(m.doc.activeElement, m.sessionsButton);

  m.doc.activeElement = m.body;
  m.sessionsButton.dispatch("click");
  assert.equal(m.drawer.open, true);
  assert.equal(m.sessionsButton.attributes["aria-expanded"], "true");
  m.drawer.dispatch("click", { target: m.drawer });
  assert.equal(m.drawer.open, false);
  assert.equal(m.sessionsButton.attributes["aria-expanded"], "false");
  assert.equal(m.doc.activeElement, m.sessionsButton);

  m.sessionsButton.focus();
  m.sessionsButton.dispatch("click");
  assert.equal(m.drawer.open, true);
  m.drawer.close();
  assert.equal(m.sessionsButton.attributes["aria-expanded"], "false");
  assert.equal(m.doc.activeElement, m.sessionsButton);
}

// A touch click need not move focus from the composer to the opener.
{
  const m = makeChatListEnv({ mobile: true });
  const composer = { focus() { m.doc.activeElement = this; } };
  composer.focus();
  m.sessionsButton.dispatch("click");
  m.drawer.close();
  assert.equal(m.doc.activeElement, m.sessionsButton);
}

// Desktop: toggle via menu button, close on Escape, restore focus, ignore Escape behind dialogs, sync across resize.
{
  const d = makeChatListEnv({ mobile: false });
  assert.equal(d.rail.hidden, false);
  assert.equal(d.sessionsButton.attributes["aria-expanded"], "true");
  assert.equal(d.sessionsButton.attributes["aria-controls"], "session-rail");
  assert.equal("aria-haspopup" in d.sessionsButton.attributes, false);

  d.railChild.focus();
  let prevented = false;
  d.doc.dispatch("keydown", { key: "Escape", defaultPrevented: false, preventDefault: () => { prevented = true; } });
  assert.equal(prevented, true);
  assert.equal(d.rail.hidden, true);
  assert.equal(d.sessionsButton.attributes["aria-expanded"], "false");
  assert.equal(d.doc.activeElement, d.sessionsButton);

  d.sessionsButton.dispatch("click");
  assert.equal(d.rail.hidden, false);
  assert.equal(d.sessionsButton.attributes["aria-expanded"], "true");
  assert.equal(d.refreshes(), 1);

  d.setOpenDialog(true);
  d.doc.dispatch("keydown", { key: "Escape", defaultPrevented: false, preventDefault: () => {} });
  assert.equal(d.rail.hidden, false);
  d.setOpenDialog(false);
  d.doc.dispatch("keydown", { key: "Escape", defaultPrevented: true, preventDefault: () => {} });
  assert.equal(d.rail.hidden, false);

  d.railChild.focus();
  d.sessionsButton.dispatch("click");
  assert.equal(d.rail.hidden, true);
  assert.equal(d.sessionsButton.attributes["aria-expanded"], "false");
  assert.equal(d.doc.activeElement, d.sessionsButton);

  d.sessionsButton.dispatch("click");
  assert.equal(d.rail.hidden, false);
  d.media.matches = true;
  d.media.dispatch("change", { matches: true });
  assert.equal(d.sessionsButton.attributes["aria-expanded"], "false");
  assert.equal(d.sessionsButton.attributes["aria-controls"], "session-drawer");
  assert.equal(d.sessionsButton.attributes["aria-haspopup"], "dialog");

  d.sessionsButton.dispatch("click");
  assert.equal(d.drawer.open, true);
  d.media.matches = false;
  d.media.dispatch("change", { matches: false });
  assert.equal(d.drawer.open, false);
  assert.equal(d.sessionsButton.attributes["aria-expanded"], "true");
  assert.equal(d.sessionsButton.attributes["aria-controls"], "session-rail");
  assert.equal("aria-haspopup" in d.sessionsButton.attributes, false);
  assert.equal(d.doc.activeElement, d.sessionsButton);
}

console.log("Chat list uses registered names, the shared status, last activity, stable buttons, and menu controls.");
