// Date lines between the days of the chat of one agent: table checks against a stand-in DOM, in a fixed time zone. They need
// no browser. The checks of a room and the browser checks are in test_date_lines.js. All names and messages are invented.
const assert = require("node:assert/strict");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const web = path.join(__dirname, "..", "parlor_room", "web");

// The chat reads the day of the device, so the process zone is fixed here, before the page modules load.
process.env.TZ = "America/Chicago";
const utc = (year, month, day, hour = 0, minute = 0, second = 0) => Math.floor(Date.UTC(year, month - 1, day, hour, minute, second) / 1000);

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
      child.remove?.();
      const at = before ? node.children.indexOf(before) : node.children.length;
      node.children.splice(at < 0 ? node.children.length : at, 0, child);
      child.parentNode = node;
      return child;
    },
    contains(target) { return target === node || node.children.some(child => typeof child !== "string" && child.contains(target)); },
    prepend(...children) { for (const child of children) node.insertBefore(child, node.children[0] ?? null); },
    remove() { const siblings = node.parentNode?.children; const at = siblings ? siblings.indexOf(node) : -1; if (at >= 0) siblings.splice(at, 1); node.parentNode = null; },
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
    closest(selector) { return node.classList.contains(selector.slice(1)) ? node : node.parentNode?.closest?.(selector) ?? null; },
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
    ["an answered line is a row of its day: under that day's line, which it can have alone",
      state => {
        globalThis.ResizeObserver = class { observe() {} unobserve() {} };
        const line = (id, at) => ({ id, at, word: "allowed", summary: "Run it?", short: "Run it?", parts: [{ name: "Command", text: "ls" }] });
        state.events = [chatMsg("e1", day0), chatMsg("e2", day2)]; state.answered = [line("a1", day0 + 60), line("a2", day1)]; draw(state);
      },
      [["line", labelOf(day0)], ["message", "e1"], ["answered"], ["line", labelOf(day1)], ["answered"], ["line", labelOf(day2)], ["message", "e2"]]],
    ["a later answer follows an older activity group even when its steps span midnight",
      state => {
        globalThis.ResizeObserver = class { observe() {} unobserve() {} };
        state.events = [toolMsg("t1", day0), toolMsg("t2", day1 + 60)];
        state.answered = [{ id: "a1", at: day1, word: "allowed", summary: "Run it?", short: "Run it?",
          parts: [{ name: "Command", text: "ls" }] }];
        draw(state);
        state.events.push(toolMsg("t3", day1 + 120));
        draw(state);
      },
      [["line", labelOf(day0)], ["activity"], ["line", labelOf(day1)], ["answered"]]],
    ["a waiting message stays below an answered line and its later day's date line",
      state => {
        globalThis.ResizeObserver = class { observe() {} unobserve() {} };
        const line = (id, at) => ({ id, at, word: "allowed", summary: "Run it?", short: "Run it?", parts: [{ name: "Command", text: "ls" }] });
        state.events = [chatMsg("e1", day0)]; state.outbox = [waitingCopy(day1)]; draw(state);
        state.answered = [line("a1", day1)]; draw(state);
      },
      [["line", labelOf(day0)], ["message", "e1"], ["line", labelOf(day1)], ["answered"], ["message", "sent-1"]]],
  ];

  for (const [label, script, expected] of cases) {
    byId.get("events").replaceChildren();
    script(live());
    assert.deepEqual(shapeOf(), expected, label);
  }

});
