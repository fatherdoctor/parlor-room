// Date lines between the days of a room feed and of the chat of one agent: table checks in a fixed time zone
// (including DST transitions) and browser checks at 390x844 and 1280 wide with Playwright and Chromium (CHROMIUM_PATH
// names a system browser). All names and messages are invented, and no request leaves this file.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
// The table tests draw the real modules against a stand-in DOM; they need no browser and no python3, so the web folder
// is worked out here. The browser helpers take serveApp from web_source.js only when a browser is present.
const web = path.join(__dirname, "..", "parlor_room", "web");

let chromium;
try {
  ({ chromium } = require("playwright"));
} catch {
  // The table test needs no browser; browser checks skip when Playwright is absent.
}
const browserTest = (name, fn) => test(name, chromium ? {} : { skip: "Playwright is not installed" }, fn);

const origin = "http://localhost";
const ZONE = "America/Chicago";
// The chat of one agent reads the day of the device, so the process zone is fixed here, before the page modules load.
process.env.TZ = ZONE;
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const desk = { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" };
const members = [
  { ...fixture.members[0], id: "rivet", handle: "rivet", handles: ["rivet"], label: "Rivet",
    profile: { name: "Rivet", look: "teal", face: null } },
  { ...fixture.members[1], id: "moss", handle: "moss", handles: ["moss"], label: "Moss",
    profile: { name: "Moss", look: "amber", face: null } },
];
const load = name => import(pathToFileURL(path.join(web, "room-feed", name)).href);
const utc = (year, month, day, hour = 0, minute = 0, second = 0) => Math.floor(Date.UTC(year, month - 1, day, hour, minute, second) / 1000);
const msg = (seq, timestamp, extra = {}) => ({
  id: `dd${String(seq).padStart(30, "0")}`, seq, kind: "message", role: "assistant",
  text: `Message ${seq}\nwith\nfive\nshort\nlines`, timestamp, sender_id: "rivet", mentions: [], ...extra,
});
const snapshotOf = (messages, extra = {}) => ({
  ...fixture, earlier: null, images: {}, people: {}, members, messages, ...extra,
});

// --- Table checks in a fixed time zone, including DST transitions ---

test("date lines follow device days, locales, hidden rows, clock changes, earlier pages and grouping", async () => {
  const { feedEntries, joinPage } = await load("feed.js");
  const linesOf = (items, options = {}) => feedEntries(items, { timeZone: ZONE, locale: "en-US", ...options })
    .map(({ item, dateLine, follows }) => [item.seq, dateLine?.label ?? null, follows]);

  // All UTC instants below are interpreted in America/Chicago (CST = UTC-6, CDT = UTC-5).
  const cases = [
    ["one message on its own day gets a date line above it",
      [msg(1, utc(2026, 12, 30, 18, 0))], {},
      [[1, "Wednesday, 12/30/2026", false]]],
    ["device time zone splits across local midnight even when UTC is one day, and breaks grouping",
      [msg(1, utc(2026, 12, 31, 5, 59)), msg(2, utc(2026, 12, 31, 6, 1)), msg(3, utc(2026, 12, 31, 6, 3))], {},
      [[1, "Wednesday, 12/30/2026", false], [2, "Thursday, 12/31/2026", false], [3, null, true]]],
    ["a pending post from yesterday at the live end does not repeat yesterday's line",
      [msg(1, utc(2026, 12, 31, 5, 59)), msg(2, utc(2026, 12, 31, 6, 1)),
        msg(3, utc(2026, 12, 31, 5, 59, 30))], { grouped: false },
      [[1, "Wednesday, 12/30/2026", false], [2, "Thursday, 12/31/2026", false], [3, null, false]]],
    ["direct room also resets follows after a date line",
      [msg(1, utc(2026, 12, 31, 5, 59)), msg(2, utc(2026, 12, 31, 6, 1)), msg(3, utc(2026, 12, 31, 8, 0))],
      { grouped: false },
      [[1, "Wednesday, 12/30/2026", false], [2, "Thursday, 12/31/2026", false], [3, null, true]]],
    ["days without messages, unshown acknowledgements and unknown kinds leave no date line",
      [
        msg(1, utc(2026, 12, 27, 18, 0), { kind: "working", text: "On it." }),
        msg(2, utc(2026, 12, 28, 18, 0)),
        msg(3, utc(2026, 12, 29, 18, 0), { kind: "card", text: "Unshown." }),
        msg(4, utc(2026, 12, 30, 18, 0)),
        msg(5, utc(2026, 12, 30, 18, 1), { kind: "working", text: "On it." }),
        msg(6, utc(2026, 12, 30, 18, 2)),
      ], {},
      [[2, "Monday, 12/28/2026", false], [4, "Wednesday, 12/30/2026", false], [6, null, true]]],
    ["a shown note gets its day line; removing the sole message of a day leaves no line",
      [msg(1, utc(2026, 12, 29, 18, 0), { kind: "note", mentions: ["moss"] }), msg(3, utc(2026, 12, 31, 18, 0))], {},
      [[1, "Tuesday, 12/29/2026", false], [3, "Thursday, 12/31/2026", false]]],
    ["browser language controls date order and keeps a four-digit year (de-DE)",
      [msg(1, utc(2026, 12, 30, 18, 0))], { locale: "de-DE" },
      [[1, "Mittwoch, 30.12.2026", false]]],
    ["browser language controls date order and keeps a four-digit year (en-GB)",
      [msg(1, utc(2026, 12, 30, 18, 0))], { locale: "en-GB" },
      [[1, "Wednesday, 30/12/2026", false]]],
    ["DST spring-forward day (23 hours in America/Chicago): 23:30 CDT stays on Sunday, 00:05 CDT starts Monday",
      [
        msg(1, utc(2026, 3, 8, 6, 30)),  // 00:30 CST
        msg(2, utc(2026, 3, 8, 8, 30)),  // 03:30 CDT (after 02:00 jump)
        msg(3, utc(2026, 3, 9, 4, 30)),  // 23:30 CDT (still Sunday)
        msg(4, utc(2026, 3, 9, 5, 5)),   // 00:05 CDT (Monday, 23h 35m after seq 1)
      ], {},
      [[1, "Sunday, 3/8/2026", false], [2, null, false], [3, null, false], [4, "Monday, 3/9/2026", false]]],
    ["DST fall-back day (25 hours in America/Chicago): repeated hour and 23:30 CST stay on Sunday",
      [
        msg(1, utc(2026, 11, 1, 5, 30)), // 00:30 CDT
        msg(2, utc(2026, 11, 1, 6, 30)), // 01:30 CDT
        msg(3, utc(2026, 11, 1, 7, 30)), // 01:30 CST (repeated hour)
        msg(4, utc(2026, 11, 2, 5, 30)), // 23:30 CST (24h after seq 1, still Sunday)
        msg(5, utc(2026, 11, 2, 6, 5)),  // 00:05 CST (Monday)
      ], {},
      [[1, "Sunday, 11/1/2026", false], [2, null, false], [3, null, false], [4, null, false], [5, "Monday, 11/2/2026", false]]],
    ["prepending earlier messages of the same day moves the date line above the first one without duplicating it",
      joinPage(
        { messages: [msg(10, utc(2026, 12, 30, 20, 0)), msg(11, utc(2026, 12, 30, 21, 0))], earlier: 10, images: {}, people: {} },
        { messages: [msg(8, utc(2026, 12, 29, 20, 0)), msg(9, utc(2026, 12, 30, 15, 0)), msg(10, utc(2026, 12, 30, 20, 0))],
          earlier: null, images: {}, people: {} },
      ).messages, {},
      [[8, "Tuesday, 12/29/2026", false], [9, "Wednesday, 12/30/2026", false], [10, null, false], [11, null, false]]],
  ];

  for (const [label, items, options, expected] of cases) {
    assert.deepEqual(linesOf(items, options), expected, label);
  }
});

// --- The chat of one agent: the same line, drawn by messages/ui-messages.js ---

// A stand-in DOM for the page modules: what Preact needs to draw a row, and what renderEvents reads of the list.
function stand(tag, text = "") {
  const node = {
    tag, className: "", dataset: {}, attributes: {}, children: text ? [text] : [], parentNode: null, open: false,
    hidden: false, style: {}, listeners: {}, data: text, scrollTop: 0, scrollHeight: 0, clientHeight: 0,
    classList: {
      add(...names) { for (const name of names) node.classList.contains(name) || (node.className = `${node.className} ${name}`.trim()); },
      remove(...names) { node.className = node.className.split(" ").filter(name => name && !names.includes(name)).join(" "); },
      contains(name) { return node.className.split(" ").includes(name); },
      toggle(name, force) { const on = force ?? !node.classList.contains(name); on ? node.classList.add(name) : node.classList.remove(name); return on; },
    },
    get childNodes() { return node.children; },
    get firstChild() { return node.children[0] ?? null; },
    get firstElementChild() { return node.children[0] ?? null; },
    get lastElementChild() { return node.children.at(-1) ?? null; },
    get nextSibling() { return node.parentNode?.children[node.parentNode.children.indexOf(node) + 1] ?? null; },
    get previousElementSibling() {
      const siblings = node.parentNode?.children ?? [];
      return siblings.indexOf(node) > 0 ? siblings[siblings.indexOf(node) - 1] ?? null : null;
    },
    get textContent() { return node.children.map(child => typeof child === "string" ? child : child.textContent).join(""); },
    set textContent(value) { node.children = [String(value)]; },
    setAttribute(name, value) {
      node.attributes[name] = String(value);
      if (name === "class") node.className = String(value);
      else if (name.startsWith("data-")) node.dataset[name.slice(5).replace(/-(.)/g, (_, letter) => letter.toUpperCase())] = String(value);
    },
    getAttribute(name) { return node.attributes[name] ?? null; },
    addEventListener(name, fn) { (node.listeners[name] ??= []).push(fn); },
    append(...children) { for (const child of children) if (typeof child !== "string") child.parentNode = node; node.children.push(...children); },
    appendChild(child) { node.append(child); return child; },
    insertBefore(child, before) {
      child.parentNode?.remove?.();
      const at = before ? node.children.indexOf(before) : node.children.length;
      node.children.splice(at < 0 ? node.children.length : at, 0, child);
      child.parentNode = node;
      return child;
    },
    prepend(...children) { for (const child of children) node.insertBefore(child, node.children[0] ?? null); },
    remove() { const siblings = node.parentNode?.children; if (siblings) siblings.splice(siblings.indexOf(node), 1); node.parentNode = null; },
    removeChild(child) { const siblings = node.children; const at = siblings.indexOf(child); if (at >= 0) siblings.splice(at, 1); child.parentNode = null; return child; },
    replaceChildren(...children) { node.children = []; node.append(...children); },
    querySelectorAll(selector) {
      const match = child => {
        if (selector === "details.activity") return child.tag === "details" && child.classList.contains("activity");
        if (selector === "[data-activity-id]") return child.dataset?.activityId !== undefined;
        if (selector === ":scope > .answered") return child.classList.contains("answered");
        if (selector === "[data-found]") return child.dataset?.found !== undefined;
        if (selector === "[data-message-id], [data-activity-id]") {
          return child.dataset?.messageId !== undefined || child.dataset?.activityId !== undefined;
        }
        if (selector.startsWith(".")) return child.classList.contains(selector.slice(1).split(/[\s.\[]/)[0]);
        return false;
      };
      return node.children.flatMap(child => {
        if (typeof child === "string") return [];
        return [...(match(child) ? [child] : []), ...(child.querySelectorAll?.(selector) ?? [])];
      });
    },
    querySelector(selector) { return node.querySelectorAll(selector)[0] ?? null; },
    getBoundingClientRect() { return { x: 0, y: 0, width: 0, height: 0, left: 0, top: 0, right: 0, bottom: 0 }; },
    focus() { globalThis.document.activeElement = node; },
  };
  return node;
}

const byId = new Map();
globalThis.document = {
  createElement: tag => stand(tag),
  createTextNode: text => stand(null, String(text)),
  getElementById: id => { if (!byId.has(id)) byId.set(id, stand("div")); return byId.get(id); },
  activeElement: null,
};

const chatMsg = (id, timestamp, role = "assistant", extra = {}) =>
  ({ id, kind: "message", role, text: `Message ${id}`, timestamp, ...extra });
const toolMsg = (id, timestamp) => ({ id, kind: "tool", role: "system", text: "Done", summary: "Done", call_id: id, timestamp });
// A note of its own row: a notice with the role of a message stands apart; a system note joins a line of steps.
const noteMsg = (id, timestamp) => ({ id, kind: "notice", role: "assistant", text: "A note", timestamp });
// A message that waits to be sent: no time of its own, it stands at the end of the rows (rowsInOrder).
const waitingCopy = at => ({ id: "sent-1", session: "kite", text: "Waiting", generation: 1, before: new Set(), pictures: [],
  file: null, repeats: null, delivery: "sent", stage: "queued", line: "", mark: "m1", at });
const labelOf = stamp => new Intl.DateTimeFormat(undefined, { weekday: "long", year: "numeric", month: "numeric", day: "numeric" })
  .format(new Date(stamp * 1000));
const shapeOf = () => byId.get("events").children.flatMap(node => {
  if (node.classList.contains("newest") || node.classList.contains("load-earlier")) return [];
  if (node.classList.contains("date-line")) return [["line", node.textContent]];
  if (node.classList.contains("message")) return [["message", node.dataset.messageId ?? null]];
  if (node.classList.contains("turn-diff")) return [["chip"]];
  if (node.classList.contains("activity")) return [["activity"]];
  return [[node.className || node.tag]];
});

test("date lines in the chat of one agent follow device days, hidden rows, rows without a time, earlier pages, a search window and midnight", async () => {
  const { renderEvents } = await import(pathToFileURL(path.join(web, "messages/ui-messages.js")).href);
  const draw = state => renderEvents(state);
  const live = extra => ({ id: "kite", connection: "connected", status: "Connected", controls: { active: true },
    events: [], older: [], pending: [], generation: 1, ...extra });
  const day0 = utc(2026, 12, 29, 18, 0);  // Tuesday 12/29
  const day1 = utc(2026, 12, 30, 18, 0);  // Wednesday 12/30
  const day2 = utc(2026, 12, 31, 18, 0);  // Thursday 12/31
  const now = Math.floor(Date.now() / 1000);  // the day the page is open on
  const cases = [
    ["the line stands above the first message of the list, on its own day",
      state => { state.events = [chatMsg("e1", day1)]; draw(state); },
      [["line", labelOf(day1)], ["message", "e1"]]],
    ["one line per day, and the day the page is open on gets one too",
      state => { state.events = [chatMsg("e1", day0), chatMsg("e2", now)]; draw(state); },
      [["line", labelOf(day0)], ["message", "e1"], ["line", labelOf(now)], ["message", "e2"]]],
    ["before the first shown row of a day stands the line, whatever it is: steps and a note, then a message",
      state => { state.events = [chatMsg("e1", day0), toolMsg("t1", day1), noteMsg("n1", day1 + 60), chatMsg("e2", day1 + 120)]; draw(state); },
      [["line", labelOf(day0)], ["message", "e1"], ["line", labelOf(day1)], ["activity"], ["message", "n1"], ["message", "e2"]]],
    ["a day whose rows are all hidden leaves no line",
      state => {
        state.events = [
          { id: "p1", kind: "peer", role: "system", direction: "sent", call_id: "c1", text: "Hi", timestamp: day1 },
          { id: "p2", kind: "tool", role: "system", tool_result: true, call_id: "c1", text: "Done", timestamp: day2 },
        ];
        draw(state);
      },
      [["line", labelOf(day1)], ["activity"]]],
    // A group left with only a folded result draws no row, so it takes no slot in `starts`; the row after it keeps its
    // own day, and that day still gets its line.
    ["a step group whose every row is folded draws no row, and the next day still gets its line",
      state => {
        state.events = [{ id: "send-1", kind: "peer", role: "system", direction: "sent", call_id: "c-fold", text: "Hi", timestamp: day1 },
          chatMsg("m1", day1), { id: "res-1", kind: "tool", role: "system", tool_result: true, call_id: "c-fold", text: "Done", timestamp: day1 },
          chatMsg("m2", day2)];
        draw(state);
      },
      [["line", labelOf(day1)], ["activity"], ["message", "m1"], ["line", labelOf(day2)], ["message", "m2"]]],
    ["a row without a time belongs to the day of the row before it",
      state => { state.events = [chatMsg("e1", day1), chatMsg("e2", null), chatMsg("e3", day1 + 60)]; draw(state); },
      [["line", labelOf(day1)], ["message", "e1"], ["message", "e2"], ["message", "e3"]]],
    ["a hidden result before a visible step does not set its day",
      state => {
        state.events = [{ id: "p1", kind: "peer", role: "system", direction: "sent", call_id: "c1", timestamp: day0 },
          chatMsg("e1", day0), { id: "r1", kind: "tool", role: "system", tool_result: true, call_id: "c1", timestamp: day1 },
          toolMsg("t1", day2)];
        draw(state);
      },
      [["line", labelOf(day0)], ["activity"], ["message", "e1"], ["line", labelOf(day2)], ["activity"]]],
    ["a waiting message stays below all lines and gets none of its own",
      state => {
        state.events = [chatMsg("e1", utc(2026, 12, 30, 23, 0))]; state.outbox = [waitingCopy(day1)]; draw(state);
        state.events.push(chatMsg("e2", day2)); draw(state);  // Thursday 12/31
      },
      [["line", labelOf(utc(2026, 12, 30, 23, 0))], ["message", "e1"], ["line", labelOf(day2)], ["message", "e2"], ["message", "sent-1"]]],
    ["earlier messages of the same day move the line above the first one, and there is never a second",
      state => {
        state.events = [chatMsg("e2", day1), chatMsg("e3", day1 + 60)]; draw(state);
        state.older = [chatMsg("e1", day1 - 60)]; draw(state);
      },
      [["line", labelOf(day1)], ["message", "e1"], ["message", "e2"], ["message", "e3"]]],
    ["the window of a search result draws one line per day above its first row",
      state => {
        state.found = { events: [chatMsg("e1", day0 - 60), chatMsg("e2", day1), chatMsg("e3", day1 + 60)], earlier: null, week: false };
        draw(state);
      },
      [["line", labelOf(day0 - 60)], ["message", "e1"], ["line", labelOf(day1)], ["message", "e2"], ["message", "e3"]]],
    ["a page open over midnight draws the new day's line before its first row",
      state => {
        state.events = [chatMsg("e1", utc(2026, 12, 31, 5, 59))]; draw(state);  // Wednesday 12/30, 23:59 in the zone
        state.events.push(chatMsg("e2", utc(2026, 12, 31, 6, 1))); draw(state);  // Thursday 12/31, 00:01
      },
      [["line", labelOf(utc(2026, 12, 31, 5, 59))], ["message", "e1"], ["line", labelOf(utc(2026, 12, 31, 6, 1))], ["message", "e2"]]],
    ["the date line of a group of steps goes with it when the group is drawn again",
      state => {
        state.events = [toolMsg("t1", day1)]; draw(state);
        state.events.push(toolMsg("t2", day1 + 60)); draw(state);  // the second step joins the group, which is drawn again
      },
      [["line", labelOf(day1)], ["activity"]]],
  ];

  for (const [label, script, expected] of cases) {
    byId.get("events").replaceChildren();
    script(live());
    assert.deepEqual(shapeOf(), expected, label);
  }

  // A line is no message: no buttons, nothing that counts a row, and a screen reader reads the date once.
  byId.get("events").replaceChildren();
  draw(live({ events: [chatMsg("e1", day1)] }));
  const line = byId.get("events").children[0];
  assert.ok(line.classList.contains("date-line"));
  assert.equal(line.getAttribute("role"), "separator");
  assert.equal(line.getAttribute("aria-label"), labelOf(day1));
  assert.equal(line.firstElementChild.getAttribute("aria-hidden"), "true");
  assert.equal(line.dataset.messageId, undefined);
  assert.equal(line.dataset.activityId, undefined);
  const buttons = [];
  const walk = node => { for (const child of node.children) { if (typeof child !== "string") { if (child.tag === "button") buttons.push(child); walk(child); } } };
  walk(line);
  assert.deepEqual(buttons, [], "no button in the line");
});

// The chat draws the room's own line: feed.js exports DateLine, and it says the day once to a screen reader.
test("the shared DateLine draws the separator both pages use", async () => {
  const { DateLine } = await load("feed.js");
  const { html, render } = await import(pathToFileURL(path.join(web, "vendor/preact-htm.js")).href);
  const host = document.createElement("div");
  render(html`<${DateLine} day="2026-12-30" label="Wednesday, 12/30/2026" />`, host);
  const line = host.firstChild;
  assert.ok(line.classList.contains("date-line"));
  assert.equal(line.getAttribute("role"), "separator");
  assert.equal(line.getAttribute("aria-label"), "Wednesday, 12/30/2026");
  assert.equal(line.firstElementChild.getAttribute("aria-hidden"), "true");
  assert.equal(line.textContent, "Wednesday, 12/30/2026");
});

// --- Browser checks ---

async function withRoom(run, { viewport = { width: 1280, height: 720 }, locale = "en-US", timezoneId = ZONE,
  history, search } = {}) {
  const { serveApp } = require("./web_source.js");
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const context = await browser.newContext({ viewport, locale, timezoneId });
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        constructor(url) { super(); this.url = url; window.testStream = this; }
        close() {}
      };
    });
    await page.route(`${origin}/**`, route => {
      const url = new URL(route.request().url());
      if (url.pathname === "/api/sessions") {
        return route.fulfill({ json: { site: { name: "Example site" }, sessions: [desk] } });
      }
      if (url.pathname === "/api/room/summary") {
        return route.fulfill({ json: { room_generation: fixture.room_generation, last_seq: 0, member_count: 2 } });
      }
      if (url.pathname === "/api/room/history" && history) {
        return route.fulfill({ json: history(url.searchParams) });
      }
      if (url.pathname === "/api/search" && search) {
        return route.fulfill({ json: search(url.searchParams) });
      }
      return serveApp(route, url.pathname);
    });
    await page.goto(`${origin}/#s=desk`, { waitUntil: "load" });
    await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
    const emit = data => page.evaluate(value => window.testStream.dispatchEvent(
      new MessageEvent("snapshot", { data: JSON.stringify(value) })), data);
    await run({ page, emit });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

const topOf = (page, seq) => page.locator(`.feed [data-seq="${seq}"]`).evaluate(node => node.getBoundingClientRect().top);
const scrollFeedTo = (page, value) => page.locator(".feed").evaluate((node, top) => new Promise(resolve => {
  if (node.scrollTop === top) return resolve();
  node.addEventListener("scroll", () => requestAnimationFrame(resolve), { once: true });
  node.scrollTop = top;
}), value);

// The promises a date line keeps in a browser, once for the room and once for the chat of one agent: the list that
// holds the lines, the row the first line ends at, and the boxes that must never scroll sideways.
const PLACES = {
  room: { list: ".feed", edge: '.feed .message[data-kind="message"] > .body', overflow: ["html", ".room", ".feed"] },
  chat: { list: ".events", edge: '.events [data-message-id="e1"]', overflow: ["html", ".history", ".events"] },
};

// A screen reader reads each date once: role=separator with aria-label and an aria-hidden visual span.
const a11yOf = (page, place) => page.locator(`${place.list} .date-line`).evaluateAll(nodes => nodes.map(node => ({
  role: node.getAttribute("role"),
  label: node.getAttribute("aria-label"),
  visibleChildHidden: node.firstElementChild?.getAttribute("aria-hidden"),
  unhiddenText: [...node.childNodes].filter(child => child.nodeType === 3 || child.getAttribute?.("aria-hidden") !== "true")
    .map(child => child.textContent).join(""),
})));

// The first date line beside the row it stands above: its look, its two side lines, and the boxes around it.
const lookOf = (page, place) => page.evaluate(({ list, edge, overflow }) => {
  const line = document.querySelector(`${list} .date-line`);
  const span = line.querySelector("span");
  const message = document.querySelector(edge);
  const probe = document.createElement("span");
  probe.style.color = "var(--muted)";
  probe.style.backgroundColor = "var(--line)";
  line.parentElement.append(probe);
  const expected = { color: getComputedStyle(probe).color, line: getComputedStyle(probe).backgroundColor };
  probe.remove();
  const range = document.createRange();
  range.selectNodeContents(span);
  const style = getComputedStyle(line);
  const left = getComputedStyle(line, "::before");
  const right = getComputedStyle(line, "::after");
  const lineBox = line.getBoundingClientRect();
  const messageBox = message.getBoundingClientRect();
  return {
    display: style.display,
    color: style.color,
    expectedColor: expected.color,
    fontSize: parseFloat(style.fontSize),
    leftLine: { width: parseFloat(left.width), height: parseFloat(left.height), color: left.backgroundColor },
    rightLine: { width: parseFloat(right.width), height: parseFloat(right.height), color: right.backgroundColor },
    expectedLineColor: expected.line,
    leftDelta: Math.abs(lineBox.left - messageBox.left),
    rightDelta: Math.abs(lineBox.right - messageBox.right),
    spanRects: range.getClientRects().length,
    overflow: overflow.filter(sel => {
      const node = document.querySelector(sel);
      return node.scrollWidth > node.clientWidth;
    }),
  };
}, place);

function assertLook(metrics, textSize, expectedFontPx) {
  assert.equal(metrics.display, "flex", textSize);
  assert.equal(metrics.color, metrics.expectedColor, `${textSize}: muted text color`);
  assert.ok(Math.abs(metrics.fontSize - expectedFontPx) <= 0.5, `${textSize}: ${metrics.fontSize}`);
  assert.equal(metrics.leftLine.color, metrics.expectedLineColor, textSize);
  assert.equal(metrics.rightLine.color, metrics.expectedLineColor, textSize);
  assert.equal(metrics.leftLine.height, 1, textSize);
  assert.equal(metrics.rightLine.height, 1, textSize);
  assert.ok(metrics.leftLine.width > 0 && metrics.rightLine.width > 0, `${textSize}: lines remain visible`);
  assert.ok(metrics.leftDelta <= 1 && metrics.rightDelta <= 1, `${textSize}: lines end at message edges`);
  assert.equal(metrics.spanRects, 1, `${textSize}: date does not wrap`);
  assert.deepEqual(metrics.overflow, [], `${textSize}: no sideways scroll`);
}

for (const [width, height] of [[390, 844], [1280, 720]]) {
  browserTest(`at ${width}x${height} date lines align with messages, scale without wrapping on 390 px, break groups and never scroll sideways`,
    async () => {
      await withRoom(async ({ page, emit }) => {
        await emit(snapshotOf([
          msg(1, utc(2026, 12, 29, 18, 0), { kind: "working", text: "On it." }),
          msg(2, utc(2026, 12, 31, 5, 59), { text: "Last line before midnight." }),
          msg(3, utc(2026, 12, 31, 6, 1), { text: "First line after midnight." }),
          msg(4, utc(2026, 12, 31, 6, 3), { text: "Same agent two minutes later." }),
        ]));
        await page.locator('.feed [data-seq="4"]').waitFor();

        assert.deepEqual(await page.locator(".feed .date-line").allTextContents(), ["Wednesday, 12/30/2026", "Thursday, 12/31/2026"]);
        assert.deepEqual(await a11yOf(page, PLACES.room), [
          { role: "separator", label: "Wednesday, 12/30/2026", visibleChildHidden: "true", unhiddenText: "" },
          { role: "separator", label: "Thursday, 12/31/2026", visibleChildHidden: "true", unhiddenText: "" },
        ]);
        // After a date line the same agent shows its face and name again; two minutes later on the same day it groups.
        assert.equal(await page.locator('.feed [data-seq="3"]').getAttribute("data-follows"), null);
        assert.equal(await page.locator('.feed [data-seq="3"] .face').isVisible(), true);
        assert.equal(await page.locator('.feed [data-seq="3"] .name').isVisible(), true);
        assert.notEqual(await page.locator('.feed [data-seq="4"]').getAttribute("data-follows"), null);
        assert.equal(await page.locator('.feed [data-seq="4"] .face').count(), 0);

        for (const [textSize, expectedFontPx] of [["standard", 13], ["extra-large", 19.5]]) {
          await page.evaluate(size => { document.documentElement.dataset.textSize = size; }, textSize);
          assertLook(await lookOf(page, PLACES.room), textSize, expectedFontPx);
        }
      }, { viewport: { width, height } });
    });
}

browserTest("a wide direct room shows the reader's face and name after a date line", async () => {
  await withRoom(async ({ page, emit }) => {
    const own = { role: "user", sender_id: "operator", text: "Hello." };
    await emit(snapshotOf([
      msg(1, utc(2026, 12, 31, 5, 59), own),
      msg(2, utc(2026, 12, 31, 6, 1), own),
      msg(3, utc(2026, 12, 31, 6, 2), own),
    ], { room: { ...fixture.room, form: "direct" }, members: members.slice(0, 1) }));
    await page.locator('.room[data-form="direct"] .feed [data-seq="3"]').waitFor();
    for (const part of [".face", ".name"]) {
      assert.equal(await page.locator(`.feed .date-line + [data-seq="2"] ${part}`).isVisible(), true);
      assert.equal(await page.locator(`.feed [data-seq="3"] ${part}`).isVisible(), false);
    }
  });
});

browserTest("the browser language sets the date order in the page", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(snapshotOf([msg(1, utc(2026, 12, 30, 18, 0))]));
    await page.locator('.feed [data-seq="1"]').waitFor();
    assert.deepEqual(await page.locator(".feed .date-line").allTextContents(), ["Mittwoch, 30.12.2026"]);
  }, { locale: "de-DE", timezoneId: ZONE });
});

browserTest("Earlier messages moves the day line and keeps the reader's place, in the feed and in a search window",
  async () => {
    // Seq 40..44 on Dec 29, seq 45..59 on Dec 30. Live feed starts at 50..59; search window starts at 50..59 too.
    const olderPage = [
      ...Array.from({ length: 5 }, (_, index) => msg(40 + index, utc(2026, 12, 29, 18, index))),
      ...Array.from({ length: 5 }, (_, index) => msg(45 + index, utc(2026, 12, 30, 14, index))),
    ];
    const laterPage = Array.from({ length: 12 }, (_, index) => msg(50 + index, utc(2026, 12, 30, 20, index)));
    const livePage = Array.from({ length: 12 }, (_, index) => msg(80 + index, utc(2026, 12, 31, 18, index)));
    const pages = {
      80: { messages: Array.from({ length: 8 }, (_, index) => msg(72 + index, utc(2026, 12, 31, 14, index))), earlier: null, images: {}, people: {} },
      62: { messages: laterPage, earlier: 50, images: {}, people: {} },
      50: { messages: olderPage, earlier: null, images: {}, people: {} },
    };
    await withRoom(async ({ page, emit }) => {
      await emit(snapshotOf(livePage, { earlier: 80 }));
      await page.locator('.feed [data-seq="91"]').waitFor();
      assert.deepEqual(await page.locator(".feed .date-line").allTextContents(), ["Thursday, 12/31/2026"]);

      // Live feed: scroll to top, load older messages of the same day (12/31), verify one line above seq 72 and place kept.
      await scrollFeedTo(page, 0);
      const liveBefore = await topOf(page, 80);
      await page.locator(".feed .earlier").click();
      await page.locator('.feed [data-seq="72"]').waitFor({ state: "attached" });
      assert.deepEqual(await page.locator(".feed .date-line").allTextContents(), ["Thursday, 12/31/2026"]);
      const firstAfterLive = await page.locator(".feed > .date-line + .message").getAttribute("data-seq");
      assert.equal(firstAfterLive, "72", "date line moved above the new first message of the day");
      assert.ok(Math.abs(await topOf(page, 80) - liveBefore) <= 2, "reader keeps place in live feed");

      // Search result window: open seq 55 (12/30 afternoon), then load earlier messages (12/29 + 12/30 morning).
      await page.locator("#rail-search input").fill("Message 55");
      await page.locator("#rail-search .search-result").first().click();
      await page.waitForFunction(() => document.querySelector("[data-found]")?.dataset.seq === "55");
      assert.deepEqual(await page.locator(".feed .date-line").allTextContents(), ["Wednesday, 12/30/2026"]);

      await scrollFeedTo(page, 0);
      const winBefore = await topOf(page, 50);
      await page.locator(".feed .earlier").click();
      await page.locator('.feed [data-seq="40"]').waitFor({ state: "attached" });
      assert.deepEqual(await page.locator(".feed .date-line").allTextContents(),
        ["Tuesday, 12/29/2026", "Wednesday, 12/30/2026"]);
      const starts = await page.locator(".feed > .date-line + .message").evaluateAll(nodes => nodes.map(node => node.dataset.seq));
      assert.deepEqual(starts, ["40", "45"], "one line per day in the window, moved above the first message of 12/30");
      assert.ok(Math.abs(await topOf(page, 50) - winBefore) <= 2, "reader keeps place in search window");
    }, {
      history: params => pages[params.get("before")] ?? { messages: [], earlier: null, images: {}, people: {} },
      search: () => ({
        results: [{ chat: "desk", id: laterPage[5].id, at: "62", role: "assistant",
          before: "", match: "Message 55", after: "", timestamp: laterPage[5].timestamp }],
        more: false, unread: [],
      }),
    });
  });

browserTest("an open page crossing midnight draws the new day's line and drops it if the row is removed", async () => {
  await withRoom(async ({ page, emit }) => {
    const beforeMidnight = msg(1, utc(2026, 12, 31, 5, 58), { text: "Good night." });
    const afterMidnight = msg(2, utc(2026, 12, 31, 6, 1), { text: "Good morning." });
    await emit(snapshotOf([beforeMidnight]));
    await page.locator('.feed [data-seq="1"]').waitFor();
    assert.deepEqual(await page.locator(".feed .date-line").allTextContents(), ["Wednesday, 12/30/2026"]);

    await emit(snapshotOf([beforeMidnight, afterMidnight]));
    await page.locator('.feed [data-seq="2"]').waitFor();
    assert.deepEqual(await page.locator(".feed .date-line").allTextContents(),
      ["Wednesday, 12/30/2026", "Thursday, 12/31/2026"]);
    assert.equal(await page.locator('.feed [data-seq="2"] .face').isVisible(), true);
    assert.equal(await page.locator('.feed [data-seq="2"] .name').isVisible(), true);

    await emit(snapshotOf([beforeMidnight]));
    await page.locator('.feed [data-seq="2"]').waitFor({ state: "detached" });
    assert.deepEqual(await page.locator(".feed .date-line").allTextContents(), ["Wednesday, 12/30/2026"]);
  });
});

// --- The chat of one agent in a browser ---

const chatSession = { id: "kite", label: "Kite", provider: "claude", kind: "session", send: true };
const chatSnapshot = (events, extra = {}) => ({ status: "Connected", send: true, generation: "demo", pending: [], events, ...extra });

async function withChat(run, { viewport = { width: 1280, height: 720 }, locale = "en-US", timezoneId = ZONE, history } = {}) {
  const { serveApp } = require("./web_source.js");
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const context = await browser.newContext({ viewport, locale, timezoneId });
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        constructor(url) { super(); this.url = url; window.testStream = this; }
        close() {}
      };
    });
    await page.route(`${origin}/**`, route => {
      const url = new URL(route.request().url());
      if (url.pathname === "/api/sessions") {
        return route.fulfill({ json: { site: { name: "Example site" }, sessions: [chatSession] } });
      }
      if (url.pathname === "/api/history" && history) {
        return route.fulfill({ json: history(url.searchParams) });
      }
      return serveApp(route, url.pathname);
    });
    await page.goto(`${origin}/#s=kite`, { waitUntil: "load" });
    await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
    const emit = data => page.evaluate(value => window.testStream.dispatchEvent(
      new MessageEvent("snapshot", { data: JSON.stringify(value) })), data);
    await run({ page, emit });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

for (const [width, height] of [[390, 844], [1280, 720]]) {
  browserTest(`at ${width}x${height} the chat date lines end at the messages, scale without wrapping on 390 px and never scroll sideways`,
    async () => {
      await withChat(async ({ page, emit }) => {
        await emit(chatSnapshot([
          chatMsg("e1", utc(2026, 12, 29, 18, 0), "user"),
          chatMsg("e2", utc(2026, 12, 31, 5, 59)),   // Wednesday 12/30, 23:59 in the zone
          chatMsg("e3", utc(2026, 12, 31, 6, 1)),    // Thursday 12/31, 00:01
          chatMsg("e4", utc(2026, 12, 31, 6, 3), "user"),
        ]));
        await page.locator('.events [data-message-id="e4"]').waitFor();

        assert.deepEqual(await page.locator(".events .date-line").allTextContents(),
          ["Tuesday, 12/29/2026", "Wednesday, 12/30/2026", "Thursday, 12/31/2026"]);
        assert.deepEqual(await a11yOf(page, PLACES.chat), [
          { role: "separator", label: "Tuesday, 12/29/2026", visibleChildHidden: "true", unhiddenText: "" },
          { role: "separator", label: "Wednesday, 12/30/2026", visibleChildHidden: "true", unhiddenText: "" },
          { role: "separator", label: "Thursday, 12/31/2026", visibleChildHidden: "true", unhiddenText: "" },
        ]);

        for (const [textSize, expectedFontPx] of [["standard", 13], ["extra-large", 19.5]]) {
          await page.evaluate(size => { document.documentElement.dataset.textSize = size; }, textSize);
          assertLook(await lookOf(page, PLACES.chat), textSize, expectedFontPx);
        }
      }, { viewport: { width, height } });
    });
}

browserTest("Earlier messages in the chat moves the day line above the first row of the day and keeps the reader's place",
  async () => {
    // Live rows e50..e73 on Dec 31 (Thursday), enough to fill the page. The older page holds e39 on Dec 29
    // (Tuesday) and e40..e49 on Dec 30 (Wednesday) and Dec 31 morning (Thursday), so the Thursday line moves
    // above e45, the first row of that day.
    const live = Array.from({ length: 24 }, (_, index) => chatMsg(`e${50 + index}`, utc(2026, 12, 31, 20, index), index % 2 ? "assistant" : "user"));
    await withChat(async ({ page, emit }) => {
      await emit(chatSnapshot(live, { earlier: "e50" }));
      await page.locator('.events [data-message-id="e61"]').waitFor();
      assert.deepEqual(await page.locator(".events .date-line").allTextContents(), ["Thursday, 12/31/2026"]);

      await page.locator(".history").evaluate(node => { node.scrollTop = 0; });
      const before = await page.locator('.events [data-message-id="e50"]').evaluate(node => node.getBoundingClientRect().top);
      await page.locator(".events .load-earlier").click();
      await page.locator('.events [data-message-id="e39"]').waitFor({ state: "attached" });
      assert.deepEqual(await page.locator(".events .date-line").allTextContents(),
        ["Tuesday, 12/29/2026", "Wednesday, 12/30/2026", "Thursday, 12/31/2026"]);
      const starts = await page.locator(".events > .date-line + .message").evaluateAll(nodes => nodes.map(node => node.dataset.messageId));
      assert.deepEqual(starts, ["e39", "e40", "e45"], "one line per day, moved above the first row of the day");
      const after = await page.locator('.events [data-message-id="e50"]').evaluate(node => node.getBoundingClientRect().top);
      assert.ok(Math.abs(after - before) <= 2, "reader keeps place");

      // Open the same rows as a search window and load its earlier page.
      await page.evaluate(async rows => {
        const { getState } = await import("/core/store.js");
        const { renderEvents } = await import("/messages/ui-messages.js");
        const state = getState().chats.kite;
        state.found = { events: rows, earlier: "e50", week: false };
        renderEvents(state);
      }, live);
      await page.locator(".history").evaluate(node => { node.scrollTop = 0; });
      const winBefore = await page.locator('.events [data-message-id="e50"]').evaluate(node => node.getBoundingClientRect().top);
      await page.locator(".events .load-earlier").click();
      await page.locator('.events [data-message-id="e39"]').waitFor({ state: "attached" });
      assert.deepEqual(await page.locator(".events .date-line").allTextContents(),
        ["Tuesday, 12/29/2026", "Wednesday, 12/30/2026", "Thursday, 12/31/2026"]);
      const winStarts = await page.locator(".events > .date-line + .message").evaluateAll(nodes => nodes.map(node => node.dataset.messageId));
      assert.deepEqual(winStarts, ["e39", "e40", "e45"]);
      const winAfter = await page.locator('.events [data-message-id="e50"]').evaluate(node => node.getBoundingClientRect().top);
      assert.ok(Math.abs(winAfter - winBefore) <= 2, "reader keeps place in the search window");
    }, {
      history: () => ({
        events: [
          chatMsg("e39", utc(2026, 12, 29, 18, 0), "user"),
          ...Array.from({ length: 5 }, (_, index) => chatMsg(`e${40 + index}`, utc(2026, 12, 30, 14, index))),
          ...Array.from({ length: 5 }, (_, index) => chatMsg(`e${45 + index}`, utc(2026, 12, 31, 12, index), "user")),
        ],
        earlier: null, week: false,
      }),
    });
  });
