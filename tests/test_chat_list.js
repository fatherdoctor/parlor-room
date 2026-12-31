const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const vm = require("node:vm");

// A small stand-in for the DOM: the part that Preact uses to draw. `moves` counts the elements that were already on
// the page and were put in again, which in a browser takes the focus from them.
let moves = 0;
class Node {
  constructor(tag, data = "") {
    Object.assign(this, { tag, data, parentNode: null, childNodes: [], attributes: {}, listeners: {},
      hidden: false, title: "", type: "", dateTime: "", target: "", rel: "", onclick: null });
  }

  get firstChild() { return this.childNodes[0] ?? null; }
  get nextSibling() {
    const siblings = this.parentNode?.childNodes ?? [];
    return siblings[siblings.indexOf(this) + 1] ?? null;
  }
  get children() { return this.childNodes.filter(node => node.tag !== null); }
  contains(node) { return node === this || this.childNodes.some(child => child.contains(node)); }
  get textContent() { return this.tag === null ? this.data : this.childNodes.map(node => node.textContent).join(""); }

  insertBefore(node, next) {
    if (node.parentNode) {
      moves += 1;
      node.parentNode.removeChild(node);
    }
    this.childNodes.splice(next ? this.childNodes.indexOf(next) : this.childNodes.length, 0, node);
    node.parentNode = this;
  }
  appendChild(node) { this.insertBefore(node, null); }
  removeChild(node) {
    this.childNodes.splice(this.childNodes.indexOf(node), 1);
    node.parentNode = null;
  }

  setAttribute(name, value) { this.attributes[name] = String(value); }
  removeAttribute(name) { delete this.attributes[name]; }
  addEventListener(event, listener) { this.listeners[event] = listener; }
  click() { this.listeners.click.call(this, { type: "click" }); }
}

// The components run as the page's real modules. They look up the page elements once, at import.
globalThis.document = {
  getElementById: () => null,
  createElement: tag => new Node(tag),
  createTextNode: text => new Node(null, text),
};

const { css, declarations, moduleScript, web } = require("./web_source.js");
const page = name => import(pathToFileURL(path.join(web, name)).href);

// The body is not indented: it is one script that needs a function only to wait for the imports.
async function testList() {
const { html, render } = await page("vendor/preact-htm.js");
const { provide } = await page("core/slots.js");
const { rowClock, rowDate } = await page("messages/transcript-view.js");
const { ChatList, QuickLinks } = await page("sessions/chat-list.js");
(await page("sessions/index.js")).init();

const rail = new Node("nav");
const drawer = new Node("nav");
const sessions = [
  { id: "a", label: "Studio Planning", provider: "claude" },
  { id: "b", label: "Release Desk", provider: "codex",
    summary: { status: "Working", working: true, pending: 1, lastActivity: 1765754700 } },
  { id: "c", label: "Evening Review", provider: "gemini", summary: { status: "Provider unavailable" } },
  { id: "d", label: "Claude", provider: "claude", summary: { status: "The session is busy. Send from the terminal." } },
];
const activeState = { connection: "connected", status: "Connected", lastActivity: 1765754400 };
const states = new Map([["a", activeState]]);
let selected;
const linkSections = { "quick-links": new Node("nav"), "mobile-quick-links": new Node("nav") };
let own = [];
const env = {
  html, render, ChatList, QuickLinks,
  document: globalThis.document,
  moveChat() {},
  quickLinks: [],
  ownLinks: () => own,
  applySiteLinks: site => { own = site?.quickLinks ?? []; },
  element: id => linkSections[id],
  active: sessions[0],
  lists: [rail, drawer],
  sessions,
  states,
  selectSession: id => { selected = id; },
};
vm.createContext(env);
vm.runInContext(declarations(["renderQuickLinks", "renderSessions",
  "sessionStatus", "validSessions", "named", "newSessionState", "loadSessions"]), env);
// The parts of a row beside the icon of its agent.
const parts = row => row.children.filter(node => node.attributes.class !== "face");
// The rows of a list, which stand below the heading of the agents.
const rowsOf = list => {
  const [notice, heading, ...rows] = list.children;
  assert.equal(notice.attributes.role, "status");
  assert.deepEqual([heading.tag, heading.textContent], ["h2", "Agents"]);
  return rows;
};
env.renderSessions();

for (const list of [rail, drawer]) {
  assert.deepEqual(rowsOf(list).map(button => parts(button)[0].children.map(node => node.textContent)),
    [["Studio Planning"], ["Release Desk"], ["Evening Review"], ["Claude"]], "the name stands alone");
  assert.deepEqual(rowsOf(list).map(button => button.children[0].attributes.class), ["face", "face", "face", "face"]);
  const [first, second, third, fourth] = rowsOf(list);
  // The second line holds the dot, the word of the state, a "·" and the time of the last activity, in that order.
  const line = button => parts(button)[1].children;
  assert.deepEqual([first, second, third, fourth].map(button =>
    line(button).map(node => node.attributes.class)),
    [["status-dot", "state-word", "time-sep", "session-list-time"], ["status-dot", "state-word", "time-sep",
      "session-list-time"], ["status-dot", "state-word", "time-sep", "session-list-time"],
    ["status-dot", "state-word", "time-sep", "session-list-time"]]);
  assert.equal(line(first)[3].parentNode, parts(first)[1], "the time stands inside the status, after the word");
  assert.deepEqual([first, second, third, fourth].map(button => line(button)[1].textContent),
    ["Connected", "Waiting for approval", "Unreachable", "Working"]);
  assert.deepEqual([first, second, third, fourth].map(button => line(button)[0].attributes["data-state"]),
    ["ready", "approval", "offline", "working"]);
  const activity = new Date(activeState.lastActivity * 1000);
  assert.equal(line(first)[3].dateTime, activity.toISOString());
  assert.equal(line(first)[3].textContent, rowClock.format(activity));
  assert.equal(line(first)[3].title, rowDate.format(activity));
  assert.equal(line(first)[3].hidden, false);
  assert.equal(line(first)[2].hidden, false, "the separator stands between the word and the time");
  assert.equal(line(second)[3].dateTime, new Date(sessions[1].summary.lastActivity * 1000).toISOString());
  assert.equal(line(third)[3].hidden, true);
  assert.equal(line(third)[2].hidden, true, "the separator hides with the time");
  // The dot of the state carries its text for a screen reader: the word that the row shows beside it. The word stands for
  // the eye alone, so that a state is read once.
  assert.deepEqual([first, second, third, fourth].map(button => {
    const [dot, text] = line(button);
    return [dot.attributes.role, dot.attributes["aria-label"], text.attributes["aria-hidden"]];
  }), [["img", "Connected", "true"], ["img", "Waiting for approval", "true"], ["img", "Unreachable", "true"],
    ["img", "Working", "true"]]);
  assert.deepEqual(rowsOf(list).map(button => button.attributes["aria-current"]), ["true", "false", "false", "false"]);
  assert.deepEqual(rowsOf(list).map(button => button.attributes["data-session"]), ["a", "b", "c", "d"]);
  assert.deepEqual([first.tag, first.type, first.attributes.class], ["button", "button", "session-button"]);
  selected = undefined;
  second.click();
  assert.equal(selected, "b");
}

const [first] = rowsOf(rail);
activeState.connection = "stalled";
env.renderSessions();
assert.equal(rowsOf(rail)[0], first);
assert.equal(parts(first)[1].children[1].textContent, "Unreachable");
activeState.connection = "connected";
activeState.pending = [{}];
env.renderSessions();
assert.equal(parts(first)[1].children[1].textContent, "Waiting for approval");
assert.equal(env.sessionStatus(activeState, "Studio Planning")[0], "approval");

// A linked agent gets a row and a removed one loses it; the other rows stay in place and keep their focus.
const [, second, third, fourth] = rowsOf(rail);
moves = 0;
env.sessions = [sessions[1], sessions[2], { id: "e", label: "Night Desk", provider: "codex" }, sessions[3]];
env.renderSessions();
assert.deepEqual(rowsOf(rail).map(button => button.attributes["data-session"]), ["b", "c", "e", "d"]);
for (const [index, button] of [[0, second], [1, third], [3, fourth]]) assert.equal(rowsOf(rail)[index], button);
assert.equal(parts(rowsOf(rail)[2])[1].children[1].textContent, "Connecting…", "no summary yet");
assert.equal(moves, 0);

// A session that is away: its row says so, from the summary and, when it is the current one, from its own state.
for (const [status, connection, kind, word] of [
  ["Reconnecting…", "connected", "connecting", "Reconnecting…"],
  ["Night Desk did not come back. Its session does not run.", "connected", "offline", "Did not come back"],
  ["Reconnecting…", "disconnected", "offline", "Unreachable"],
]) {
  const away = { id: "away", label: "Night Desk", provider: "codex", summary: { status } };
  states.set("away", { connection, status });
  env.sessions = [away];
  for (const active of connection === "connected" ? [sessions[0], away] : [away]) {
    env.active = active;
    env.renderSessions();
    for (const list of [rail, drawer]) {
      const [dot, text] = parts(rowsOf(list)[0])[1].children;
      assert.deepEqual([dot.attributes["data-state"], text.textContent], [kind, word], `${status} ${connection}`);
    }
  }
}

// The slots: a row shows every component of its kind's slot, by order, and nothing of the other kind.
const given = [];
provide("list-row:session", { id: "test-note", order: 20, component: ({ entry }) => html`<em>Note ${entry.id}</em>` });
provide("list-row:room", { id: "test-room", order: 10, component: props => {
  given.push(props);
  return html`<b>${props.entry.label}</b>`;
} });
const room = { id: "side", label: "Side Table", kind: "room" };
const roomState = { connection: "connected" };
states.set("side", roomState);
env.sessions = [sessions[0], { ...sessions[1], kind: "session" }, room];
env.active = room;
env.renderSessions();
for (const list of [rail, drawer]) {
  assert.deepEqual(rowsOf(list).map(button => parts(button).map(node => node.tag)),
    [["span", "span", "em"], ["span", "span", "em"], ["b"]]);
  assert.equal(parts(rowsOf(list)[0])[2].textContent, "Note a");
  const row = rowsOf(list)[2];
  assert.equal(row.textContent, "Side Table");
  assert.equal(row.attributes["aria-current"], "true");
  selected = undefined;
  row.click();
  assert.equal(selected, "side", "a room is selected like a session");
}
assert.equal(given.length, 2);
assert.equal(given[0].entry, room);
assert.equal(given[0].state, roomState);
assert.equal(given[0].current, true);
env.active = sessions[0];
env.sessions = [];
env.renderSessions();
for (const list of [rail, drawer]) {
  assert.equal(list.children.length, 1);
  assert.equal(list.children[0].attributes.role, "status");
}

// Quick links: hidden while empty, drawn in both menus from the first answer, and opened outside the app.
const sections = Object.values(linkSections);
for (const section of sections) {
  assert.equal(section.hidden, true);
  assert.equal(section.children.length, 0);
}
Object.assign(env, {
  applySiteDisplay() {}, applySiteColor() {}, applySitePerson() {}, showNoSessions() {}, setInterval() {}, refreshSessionSummaries() {}, onHistoryChange() {},
  window: { addEventListener() {}, removeEventListener() {} },
});
env.loadSessions({ sessions: [], site: { links: [
  { label: "Team handbook", url: "https://handbook.example.com/" },
], quickLinks: [{ label: "<b>Builds</b>", url: "http://builds.example.com/status" }] } });
for (const section of sections) {
  assert.equal(section.hidden, false);
  const [heading, ...links] = section.children;
  assert.deepEqual([heading.tag, heading.textContent], ["h2", "Links"]);
  assert.deepEqual(links.map(link => [link.tag, link.textContent, link.attributes.href, link.target, link.rel]), [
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
}

// Menu button markup and CSS replace the back arrow and support a collapsible desktop rail.
const html = fs.readFileSync(path.join(web, "index.html"), "utf8");
assert.match(html, /id="session-list"><\/nav>\s*<nav [^>]*id="quick-links"[^>]* hidden><\/nav>\s*<\/div>\s*<div class="rail-foot">[\s\S]*?<\/aside>/);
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
// The rail keeps the two lines of the drawer: the dot stands beside the state word on the second line, and the time
// keeps its place even when news stands at the end of it. The old overlay, hidden-word and clipped-time rules are gone.
assert.match(styles, /\.rail \.session-button \{[^}]*grid-template-rows: auto auto;/);
assert.match(styles, /\.rail \.session-list-status \{ font-size: \.6875rem; gap: \.25rem; \}/);
assert.doesNotMatch(styles, /box-shadow: 0 0 0 2px var\(--panel\)/);
assert.doesNotMatch(styles, /\.rail \.session-list-status > \.status-dot/);
// With news the words keep the time beside them: the second line stops before the last column, and no rule hides
// the time when the number stands there.
assert.match(styles, /\.session-button:has\(> :is\(\.unread, \.new-notes\)\) \.session-list-status \{ grid-column: 2; \}/);
assert.doesNotMatch(styles, /\.rail \.session-button:has\(> :is\(\.unread, \.new-notes\)\) > \.session-list-time/);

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

function makeChatListEnv({ mobile, viewport }) {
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
    window: { matchMedia: query => {
      if (viewport) {
        const { width, height, pointer } = viewport;
        media.matches = query.split(",").some(part => [...part.matchAll(/\(([^:]+): ([^)]*)\)/g)]
          .every(([, feature, value]) => {
            if (feature === "pointer") return pointer === value;
            assert.ok(feature === "max-width" || feature === "max-height", feature);
            const pixels = parseFloat(value) * (value.endsWith("rem") ? 16 : 1);
            return (feature === "max-width" ? width : height) <= pixels;
          }));
      }
      return media;
    } },
    document: doc,
    drawer: sessionDrawer,
    rail: sessionRail,
    sessionsButton,
    refreshSessionSummaries: () => { refreshes += 1; },
  };
  vm.createContext(chatEnv);
  vm.runInContext(moduleScript("shell/phone.js") + "\n" + declarations(["initSessionDrawer"]), chatEnv);
  chatEnv.initSessionDrawer();

  return {
    sessionsButton, rail: sessionRail, railChild, drawer: sessionDrawer, drawerPanel, drawerClose, media, doc, body,
    setOpenDialog: value => { openDialog = value; },
    refreshes: () => refreshes,
  };
}

for (const [width, height, pointer, opensDrawer] of [
  [390, 844, "coarse", true],
  [844, 390, "coarse", true],
  [844, 390, "fine", false],
  [768, 1024, "coarse", false],
  [1024, 420, "coarse", false],
  [1280, 800, "fine", false],
]) {
  const view = makeChatListEnv({ viewport: { width, height, pointer } });
  view.sessionsButton.dispatch("click");
  assert.equal(view.drawer.open, opensDrawer, `${width}x${height}, ${pointer} pointer`);
  assert.equal(view.rail.hidden, !opensDrawer);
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

testList().then(() => {
  console.log("Chat list uses registered names, the shared status, last activity, stable buttons, slots, and menu controls.");
}).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
