// Browser-free: the room view and the room's row, drawn by the page's real modules over a small DOM with a simple
// layout (each child of the feed is 100 px high and the feed shows 300 px).
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");

const web = path.join(__dirname, "../parlor_room/web");
const page = name => import(pathToFileURL(path.join(web, name)).href);
const fixture = () => JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));

const ROW = 100;
const VIEW = 300;

class PageNode {
  constructor(localName, data) {
    Object.assign(this, { localName, data, nodeType: localName ? 1 : 3, parentNode: null, childNodes: [], value: "",
      onclick: null, onclose: null, oninput: null, onkeydown: null, onmousedown: null, onscroll: null, onsubmit: null });
    this.attrs = new Map();
    this.listeners = [];
    this.scrolled = 0;
  }

  getAttribute(name) { return this.attrs.get(name) ?? null; }
  setAttribute(name, value) { this.attrs.set(name, String(value)); }
  removeAttribute(name) { this.attrs.delete(name); }
  get hidden() { return this.attrs.has("hidden"); }
  set hidden(value) { if (value) this.attrs.set("hidden", ""); else this.attrs.delete("hidden"); }
  get className() { return this.getAttribute("class") ?? ""; }
  set className(value) { this.setAttribute("class", value); }
  get classList() {
    const names = () => this.className.split(" ").filter(Boolean);
    return {
      contains: name => names().includes(name),
      add: name => { this.className = [...new Set([...names(), name])].join(" "); },
      remove: name => { this.className = names().filter(item => item !== name).join(" "); },
    };
  }

  get firstChild() { return this.childNodes[0] ?? null; }
  get children() { return this.childNodes.filter(node => node.localName); }
  get nextSibling() {
    const siblings = this.parentNode?.childNodes ?? [];
    return siblings[siblings.indexOf(this) + 1] ?? null;
  }
  insertBefore(node, next) {
    node.parentNode?.removeChild(node);
    this.childNodes.splice(next ? this.childNodes.indexOf(next) : this.childNodes.length, 0, node);
    node.parentNode = this;
    return node;
  }
  appendChild(node) { return this.insertBefore(node, null); }
  append(...nodes) {
    for (const node of nodes) this.appendChild(typeof node === "string" ? new PageNode(null, node) : node);
  }
  prepend(node) { this.insertBefore(node, this.firstChild); }
  removeChild(node) {
    this.childNodes.splice(this.childNodes.indexOf(node), 1);
    node.parentNode = null;
    return node;
  }
  replaceChildren(...nodes) {
    for (const node of [...this.childNodes]) this.removeChild(node);
    this.append(...nodes);
  }
  get textContent() { return this.data ?? this.childNodes.map(node => node.textContent).join(""); }
  set textContent(text) { this.replaceChildren(new PageNode(null, text)); }

  all() { return this.childNodes.flatMap(node => [node, ...node.all()]); }
  matches(selector) {
    return selector.startsWith(".") ? this.className.split(" ").includes(selector.slice(1)) : this.localName === selector;
  }
  closest(selector) { return this.matches(selector) ? this : this.parentNode?.closest(selector) ?? null; }
  querySelectorAll(selector) { return this.all().filter(node => node.matches(selector)); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; }

  get offsetHeight() { return ROW; }
  get offsetTop() { return this.parentNode.children.indexOf(this) * ROW; }
  get clientHeight() { return VIEW; }
  get scrollHeight() { return this.children.length * ROW; }
  get scrollTop() { return this.scrolled; }
  set scrollTop(value) { this.scrolled = Math.max(0, Math.min(value, this.scrollHeight - VIEW)); }

  addEventListener(type, fn) { this.listeners.push({ type, fn }); }
  removeEventListener(type, fn) {
    this.listeners = this.listeners.filter(item => item.type !== type || item.fn !== fn);
  }
  fire(type, detail = {}) {
    const event = { ...detail, type, target: this, currentTarget: this, defaultPrevented: false,
      preventDefault() { this.defaultPrevented = true; } };
    for (const item of [...this.listeners]) if (item.type === type) item.fn.call(this, event);
    return event;
  }
  focus() { globalThis.document.activeElement = this; }
  showModal() { this.open = true; }
}

globalThis.document = {
  hidden: false,
  getElementById: () => null,
  createElement: tag => new PageNode(tag),
  createTextNode: text => new PageNode(null, text),
};
const stored = new Map();
Object.defineProperty(globalThis, "localStorage", { configurable: true, value: {
  getItem: key => stored.get(key) ?? null,
  setItem: (key, value) => { stored.set(key, value); },
} });

async function until(check) {
  for (let turn = 0; turn < 300 && !check(); turn += 1) await new Promise(resolve => { setTimeout(resolve, 10); });
  assert.ok(check(), `never true: ${check}`);
}

// Each request is kept in `requests`, and `answer(path, body)` gives its status and JSON or throws.
const requests = [];
let answer = () => ({});
globalThis.fetch = async (address, options) => {
  const body = options.body && JSON.parse(options.body);
  requests.push({ address, body });
  const { status = 200, json = {} } = await answer(address, body);
  return { ok: status < 400, status, json: async () => json };
};

let started;
const start = () => started ??= (async () => {
  const { createSlice, getState } = await page("core/store.js");
  const slices = {
    sessions: createSlice("sessions", []), activeId: createSlice("activeId", null),
    site: createSlice("site", { name: "Demo site" }), rooms: createSlice("rooms", {}),
  };
  (await page("room-feed/index.js")).init();
  const { useSlot } = await page("core/slots.js");
  const { html, render } = await page("vendor/preact-htm.js");
  const feed = await page("room-feed/feed.js");
  const { writeDraft } = await page("composer/box.js");
  const row = await page("room-feed/row.js");
  const setRoom = (id, snapshot) =>
    slices.rooms.update(rooms => ({ ...rooms, [id]: { connection: "connected", ...snapshot } }));
  return { slices, getState, useSlot, html, render, feed, writeDraft, row, setRoom };
})();

// Opens the view of one room in the elements of the page that it belongs to.
async function open(id, snapshot) {
  const env = await start();
  const { slices, useSlot, html, render, setRoom } = env;
  const workspace = new PageNode("div");
  workspace.className = "workspace";
  const main = workspace.appendChild(new PageNode("main"));
  main.className = "conversation";
  const host = main.appendChild(new PageNode("div"));
  slices.sessions.update(() => [{ id, label: "Desk", kind: "room" }]);
  slices.activeId.update(() => id);
  setRoom(id, snapshot);
  const [View] = useSlot("view:room");
  render(html`<${View} />`, host);
  await until(() => host.querySelector(".feed"));
  return { ...env, workspace, main, host, node: host.querySelector(".feed"), close: () => render(null, host) };
}

const line = (seq, extra = {}) => ({ id: `m-${seq}`, seq, kind: "message", role: "assistant", text: `Line ${seq}`,
  timestamp: 1797724800 + seq, sender_id: "claude-a", mentions: [], ...extra });
const lines = (from, to) => Array.from({ length: to - from + 1 }, (_, index) => line(from + index));
const seqs = held => held.items.map(item => item.seq);

test("an item is held once across a reconnect, and an equal list keeps its identity", async () => {
  const { feed } = await start();
  const first = feed.mergeSnapshot(undefined, { room_generation: "g", messages: lines(1, 5), earlier: null });
  const second = feed.mergeSnapshot(first, { room_generation: "g", messages: lines(4, 8), earlier: 4 });
  assert.deepEqual(seqs(second), [1, 2, 3, 4, 5, 6, 7, 8]);
  assert.equal(second.earlier, null, "the older part is held, so its cursor stays");
  assert.equal(feed.mergeSnapshot(second, { room_generation: "g", messages: lines(4, 8), earlier: 4 }).items, second.items);
  const renewed = feed.mergeSnapshot(second, { room_generation: "h", messages: lines(4, 8), earlier: 4 });
  assert.deepEqual(seqs(renewed), [4, 5, 6, 7, 8], "another generation is another room file");
});

test("a snapshot that does not reach the held list replaces it, and an earlier page fills the hole", async () => {
  const { feed } = await start();
  const first = feed.mergeSnapshot(undefined, { room_generation: "g", messages: lines(1, 5), earlier: null });
  const jumped = feed.mergeSnapshot(first, { room_generation: "g", messages: lines(9, 12), earlier: 9 });
  assert.deepEqual(seqs(jumped), [9, 10, 11, 12]);
  assert.equal(jumped.earlier, 9);
  const filled = feed.addEarlier(jumped, { messages: lines(4, 9), earlier: 4, receipts: {}, images: {} });
  assert.deepEqual(seqs(filled), [4, 5, 6, 7, 8, 9, 10, 11, 12]);
  assert.equal(filled.earlier, 4);
});

test("an acknowledgement stands once: under its message, or in its place when that is not held", async () => {
  const { feed } = await start();
  const ack = line(3, { kind: "working", for_seq: 1 });
  assert.deepEqual(feed.arrange([line(1), line(2), ack, line(4)]).map(item => item.seq), [1, 3, 2, 4]);
  assert.deepEqual(feed.arrange([line(2), ack, line(4)]).map(item => item.seq), [2, 3, 4]);
});

test("a reference of a known kind is an encoded link, and any other is text", async () => {
  const { feed } = await start();
  const links = { mail: { label: "Mail thread", url: "https://mail.example.org/threads/{id}" },
    odd: { label: "Odd", url: "javascript:alert({id})" } };
  assert.deepEqual(feed.referenceOf({ kind: "mail", id: "a/b?$&" }, links),
    { text: "Mail thread", href: "https://mail.example.org/threads/a%2Fb%3F%24%26" });
  assert.deepEqual(feed.referenceOf({ kind: "note", id: "t-1" }, links), { text: "note: t-1", href: null });
  assert.equal(feed.referenceOf({ kind: "constructor", id: "t-1" }, links).href, null);
  assert.equal(feed.referenceOf({ kind: "mail", id: ".." }, links).href, null);
  assert.equal(feed.referenceOf({ kind: "odd", id: "t-1" }, links).href, null);
  assert.equal(feed.referenceOf(undefined, links), null);
});

test("the draft's text is cleaned by the rule of the member command", async () => {
  const { feed } = await start();
  assert.equal(feed.cleanText("a\u200c\u202eb\u2028c"), "ab c");
  assert.equal(feed.cleanText("one\u00a0two\tthree\nfour\u0000"), "one two\tthree\nfour");
});

test("only one plain short paragraph is short", async () => {
  const { feed } = await start();
  assert.equal(feed.isShort("Yes, that works."), true);
  for (const text of ["", "x".repeat(41), "one\ntwo", "`code`", "- item", "1. item", "[a](https://a.example)",
    "see https://a.example", "## Title"]) assert.equal(feed.isShort(text), false, text);
});

test("the view draws the fixture in the fixed frame, with every state in words and every face empty", async () => {
  const { host, main, workspace, node, close } = await open("desk", fixture());
  await until(() => node.querySelectorAll(".message").length === 4);
  const parts = host.children.map(part => part.className);
  assert.deepEqual(parts, ["room-head", "room-strip", "feed", "arrivals", "activity-bar", "composer"]);
  assert.equal(host.querySelector(".site").textContent, "Demo site");
  assert.equal(host.querySelector(".count").textContent, "2 members");
  assert.ok(main.classList.contains("room"));
  assert.equal(main.getAttribute("data-working"), "true");
  assert.match(host.querySelector(".activity-bar").textContent, /Planner is working/);

  const [ask, ack, reply, notice] = node.querySelectorAll(".message");
  assert.deepEqual([ask, ack, reply, notice].map(row => row.getAttribute("data-kind")),
    ["message", "working", "message", "notice"]);
  assert.deepEqual([ask, ack, reply, notice].map(row => row.getAttribute("data-role")), ["operator", "agent", "agent", null]);
  assert.equal(node.textContent.split("On it.").length, 2, "the acknowledgement is drawn once");
  assert.equal(ask.querySelector(".mention").textContent, "@claude-a");
  assert.equal(ask.querySelector(".copy").textContent, "@claude-a please review the plan");
  assert.equal(ask.querySelector(".provider").textContent, "operator");
  assert.deepEqual([".name", ".handle", ".provider"].map(name => reply.querySelector(name).textContent),
    ["Reviewer", "@claude-a", "claude agent"]);
  assert.equal(reply.getAttribute("data-color"), "teal");
  assert.equal(reply.getAttribute("data-short"), "true");
  const link = reply.querySelector(".reference").querySelector("a");
  assert.deepEqual([link.textContent, link.getAttribute("href"), link.getAttribute("rel")],
    ["Mail thread", "https://mail.example.org/threads/t-4821a", "noopener noreferrer"]);

  const side = workspace.children.at(-1);
  assert.deepEqual([side.localName, side.className], ["aside", "room-side"]);
  const members = side.querySelectorAll(".member");
  assert.equal(members.length, 2);
  assert.equal(members[1].getAttribute("data-muted"), "true");
  assert.equal(members[1].getAttribute("data-working"), "true");
  assert.deepEqual(members[1].querySelectorAll(".word").map(word => word.textContent), ["Muted", "Working"]);
  for (const face of workspace.querySelectorAll(".face")) {
    assert.deepEqual([face.childNodes.length, face.getAttribute("data-face"), face.getAttribute("aria-hidden")],
      [0, "blank", "true"]);
  }

  reply.querySelector(".name").fire("click");
  await until(() => host.querySelector(".room-dialog")?.open);
  assert.match(host.querySelector(".member-card").textContent, /Handle@claude-aLabelClaude deskProviderclaudeKindLive session/);
  host.querySelector(".room-dialog").fire("close");
  await until(() => !host.querySelector(".room-dialog"));

  close();
  assert.equal(workspace.querySelector(".room-side"), null, "the column leaves with the view");
  assert.equal(main.classList.contains("room"), false);
  assert.equal(main.getAttribute("data-working"), null);
});

test("the view does not move on arrival or when earlier messages load above it", async () => {
  const base = { ...fixture(), turn: null, receipts: {}, images: {} };
  const { host, node, setRoom, close } = await open("scroll", { ...base, messages: lines(101, 110), earlier: 101 });
  await until(() => node.scrollTop === 800);
  assert.equal(host.querySelector(".new-messages"), null);

  node.scrollTop = 200;
  node.fire("scroll");
  const seen = node.querySelectorAll(".message")[1];
  assert.equal(seen.offsetTop - node.scrollTop, 0);
  setRoom("scroll", { ...base, messages: lines(101, 111), earlier: 101 });
  await until(() => host.querySelector(".new-messages"));
  assert.equal(node.scrollTop, 200);
  assert.equal(node.querySelectorAll(".message").at(-1).getAttribute("data-new"), "true");
  assert.equal(node.querySelectorAll(".new-line").length, 1);
  assert.equal(JSON.parse(stored.get("parlor-room:seen:scroll")).seq, 110, "a message out of view is not seen");

  answer = address => {
    assert.equal(address, "/api/room/history?room=scroll&before=101");
    return { json: { messages: lines(98, 100), earlier: null, receipts: {}, images: {} } };
  };
  node.querySelector(".earlier").fire("click");
  await until(() => node.querySelectorAll(".message").length === 14);
  assert.equal(node.querySelector(".earlier"), null);
  assert.equal(seen.offsetTop - node.scrollTop, 0, "the message in view stays where it was");
  assert.equal(seen.getAttribute("data-message-id"), "m-102");

  host.querySelector(".new-messages").fire("click");
  await until(() => !host.querySelector(".new-messages"));
  assert.equal(node.scrollTop, node.scrollHeight - VIEW);
  assert.equal(JSON.parse(stored.get("parlor-room:seen:scroll")).seq, 111);

  setRoom("scroll", { ...base, messages: lines(101, 112), earlier: 101 });
  await until(() => node.querySelectorAll(".message").length === 15);
  await until(() => node.scrollTop === node.scrollHeight - VIEW);
  assert.equal(host.querySelector(".new-messages"), null, "at the end the feed follows");
  close();
});

test("a 429 keeps the draft and its client_msg_id until the draft is edited", async () => {
  const { feed, row, getState, writeDraft, setRoom, html, render } = await start();
  setRoom("limits", { ...fixture(), messages: lines(1, 2) });
  writeDraft("limits", "Hello there");
  answer = () => ({ status: 429, json: { error: "human_post_limited", retry_after: 12 } });
  requests.length = 0;
  await feed.submitPost("limits", "Hello there");
  assert.equal(requests.length, 1, "a refusal is not repeated");
  assert.equal(getState().drafts.limits, "Hello there");
  const { client, state } = row.viewOf().posts.limits;
  assert.equal(state, "refused");
  assert.match(client, /^[0-9a-f]{32}$/);
  assert.deepEqual(requests[0].body, { room: "limits", text: "Hello there", client_msg_id: client });
  const host = new PageNode("div");
  render(html`<${feed.SendLine} viewId="limits" text="Hello there" />`, host);
  assert.match(host.textContent, /^Too many messages\. The draft is kept\. Try again after \d\d:\d\d:\d\d\.$/);
  render(null, host);

  feed.editPost("limits", "Hello there");
  await feed.submitPost("limits", "Hello there");
  assert.equal(requests[1].body.client_msg_id, client, "the unchanged draft keeps its id");
  feed.editPost("limits", "Hello there!");
  feed.editPost("limits", "Hello there");
  answer = () => ({});
  await feed.submitPost("limits", "Hello there");
  assert.notEqual(requests[2].body.client_msg_id, client, "an edit ends the old id");
  assert.equal(getState().drafts.limits, "", "a taken message leaves the box");
  assert.equal(row.viewOf().posts.limits, undefined);
});

test("a lost answer is repeated with one id, then unconfirmed, and the stream settles it", async () => {
  const { feed, row, getState, writeDraft, setRoom } = await start();
  Object.assign(feed.WAITS, { answer: 1000, repeats: [1, 1, 1] });
  setRoom("lost", { ...fixture(), messages: lines(1, 2) });
  writeDraft("lost", "Are you there?");
  answer = () => { throw new TypeError("network"); };
  requests.length = 0;
  await feed.submitPost("lost", "Are you there?");
  assert.equal(requests.length, 4);
  assert.equal(new Set(requests.map(item => item.body.client_msg_id)).size, 1);
  const { client, state } = row.viewOf().posts.lost;
  assert.equal(state, "unconfirmed");
  assert.equal(getState().drafts.lost, "Are you there?");

  await feed.submitPost("lost", "Are you there?");
  assert.equal(requests.at(-1).body.client_msg_id, client, "a retry by hand cannot store it twice");
  setRoom("lost", { ...fixture(), messages: [...lines(1, 2), line(3, { role: "user", sender_id: "operator",
    text: "Are you there?", client_msg_id: client })] });
  assert.equal(row.viewOf().posts.lost, undefined);
  assert.equal(getState().drafts.lost, "");
});

test("an arrival on the stream stops the repeats, and text typed meanwhile stays", async () => {
  const { feed, getState, writeDraft, setRoom } = await start();
  Object.assign(feed.WAITS, { answer: 1000, repeats: [1, 1, 1] });
  setRoom("race", { ...fixture(), messages: lines(1, 2) });
  writeDraft("race", "First");
  requests.length = 0;
  answer = (address, body) => {
    writeDraft("race", "First, and more");
    setRoom("race", { ...fixture(), messages: [...lines(1, 2), line(3, { role: "user", text: "First",
      sender_id: "operator", client_msg_id: body.client_msg_id })] });
    throw new TypeError("network");
  };
  await feed.submitPost("race", "First");
  assert.equal(requests.length, 1);
  assert.equal(getState().drafts.race, "First, and more");
});

test("Send says why it is blocked, and a blocked draft is not posted", async () => {
  const { feed, setRoom } = await start();
  assert.equal(feed.blockReason(undefined), "Connecting…");
  assert.equal(feed.blockReason({ connection: "disconnected" }), "Connection lost. Reconnecting…");
  assert.equal(feed.blockReason({ connection: "connected", policy: { may_send: false, send_reason: "read_only" } }),
    "Sending is off in this room: read only.");
  assert.equal(feed.blockReason({ connection: "connected" }), "");
  setRoom("blocked", { ...fixture(), connection: "stalled" });
  requests.length = 0;
  await feed.submitPost("blocked", "Hello");
  assert.equal(requests.length, 0);
});

test("a room that leaves the store takes its messages out of memory", async () => {
  const { row, slices, setRoom } = await start();
  setRoom("gone", { ...fixture() });
  assert.equal(row.viewOf().held.gone.items.length, 4);
  slices.rooms.update(({ gone, ...rooms }) => rooms);
  assert.equal(row.viewOf().held.gone, undefined);
});

test("the row shows the member count, a status word and this device's unread count", async () => {
  const { useSlot, html, render } = await start();
  const [Row] = useSlot("list-row:room");
  stored.set("parlor-room:seen:side", JSON.stringify({ generation: "g", seq: 413 }));
  answer = address => {
    assert.equal(address, "/api/room/summary?room=side");
    return { json: { room_generation: "g", last_seq: 415, member_count: 2, paused: true, muted: false } };
  };
  const host = new PageNode("button");
  render(html`<${Row} entry=${{ id: "side", label: "Side table", kind: "room" }} current=${false} />`, host);
  await until(() => host.querySelector(".unread"));
  assert.equal(host.querySelector("strong").textContent, "Side table");
  assert.equal(host.querySelector("small").textContent, "2 members");
  assert.equal(host.querySelector(".unread").textContent, "2 unread");
  assert.equal(host.querySelector(".session-list-status").textContent, "Paused");
  render(null, host);
});

test("no script or style of the room names a look or holds a color, font, shadow or corner", () => {
  for (const name of ["index.js", "feed.js", "row.js", "room-feed.css"]) {
    const text = fs.readFileSync(path.join(web, "room-feed", name), "utf8");
    assert.doesNotMatch(text, /data-look|look-[a-z]|#[0-9a-fA-F]{3,8}\b|\b(?:rgb|hsl)a?\(/, name);
    assert.doesNotMatch(text, /font-family|box-shadow|text-shadow|border-radius|url\(/, name);
  }
});
