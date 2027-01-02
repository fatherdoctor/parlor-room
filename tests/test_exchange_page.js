// The exchange page of a shared room (docs/designs/v05-exchange-room.md): the entry of the
// room menu and the people it opens, the banner and the sentence of each refusal of the exchange API, and the mark of
// an own message. Every name, site and text is invented, every request stays inside this
// file, and no test connects to a remote host.
const assert = require("node:assert/strict");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { FakeNode, fakeDocument, memoryStorage, settle } = require("./test_device_prefs.js");
const { web } = require("./web_source.js");

// The browser's UMD branch exposes Marked globally. Node loads the CommonJS branch.
globalThis.marked = require(path.join(web, "vendor/marked.umd.js"));

// Preact looks for these once, when it is imported, so they stand here before any page module (the note of
// test_exchange_page_skeleton.js).
globalThis.requestAnimationFrame = callback => setTimeout(callback, 0);
globalThis.cancelAnimationFrame = clearTimeout;

const load = name => import(pathToFileURL(path.join(web, name)).href);

// The classes of one node. The stand-in of test_device_prefs.js gives every node a plain Set, and
// markMentions in room-feed/message.js reads `contains` of the classes of each node it walks; a browser answers that
// and a Set does not.
class Classes extends Set {
  contains(word) { return this.has(word); }
}

// A node of a message row. lib/markdown.js appends plain strings to a box, and the row reads the elements and a
// query of it; these are the few places a row of the feed adds to the stand-in.
class Row extends FakeNode {
  constructor(tag, data) {
    super(tag, data);
    this.classList = new Classes();
  }
  get children() { return this.childNodes.filter(node => node.nodeType === 1); }
  get textContent() { return super.textContent; }
  set textContent(text) { this.replaceChildren(String(text)); }
  get firstElementChild() { return this.children[0] ?? null; }
  append(...nodes) {
    return super.append(...nodes.map(node => typeof node === "string" ? new FakeNode(null, node) : node));
  }
  // No code box, link or table stands in the words of this file, so a query finds nothing.
  querySelector() { return null; }
  querySelectorAll() { return []; }
}

// One page for the whole file: the modules and the slices of the page exist once per page, and the dialog of the menu
// entry stands in the body of the page, so every test of this file is one tab.
const doc = fakeDocument([["button", "open-menu"]]);
doc.createElement = tag => new Row(tag);
// The globe at the name of a member of the other site is a line picture.
doc.createElementNS = (_space, tag) => new Row(tag);
doc.createTextNode = text => new Row(null, text);
Object.assign(globalThis, {
  document: doc,
  window: Object.assign(new FakeNode("window"),
    { matchMedia: () => Object.assign(new FakeNode("media"), { matches: false }) }),
  localStorage: memoryStorage(),
});
globalThis.getComputedStyle ??= () => ({ getPropertyValue: () => "" });
globalThis.MutationObserver ??= class { observe() {} };

// One place of the body for one drawn part.
const place = () => {
  const host = doc.createElement("div");
  doc.body.append(host);
  return host;
};

// The slices of the chat list that the page modules read. A slice belongs to one page, so this file makes each once.
let chats = null;
async function openChat() {
  const { createSlice } = await load("core/store.js");
  chats ??= {
    sessions: createSlice("sessions", []),
    activeId: createSlice("activeId", null),
    rooms: createSlice("rooms", {}),
  };
  return chats;
}

// The page of this file, opened once: the modules and the slices of the page exist once per page, and a slot throws
// on a second component of one id (core/slots.js:31), so the entry module fills its slots once.
let page = null;
async function openPage() {
  if (page) return page;
  const { setMe } = await load("core/me.js");
  const { useSlot } = await load("core/slots.js");
  const { html, render } = await load("vendor/preact-htm.js");
  const { init } = await load("exchange/index.js");
  setMe(owner);
  init();
  page = { useSlot, html, render };
  return page;
}

// The person who runs the page here: an owner, so the bar offers its repairs and the window offers its changes.
const owner = { account: "kite", role: "owner", capabilities: ["read", "write", "administer"] };

// The pairing of this site ("north") with the other one ("south"), as the exchange API answers it.
const ROOM = "annex";
const PAIR = "7d1e0b9c4a2f5368";
const partner = { site: "0c93e5d1a7b84f26", slug: "south", label: "South" };
// The `exchange` key of the snapshot of the shared room (receipts.py snapshot): two rows of this site in `outbound`,
// three of the partner in `external`, which crossed with two, one and no own messages.
const exchange = {
  pair: PAIR, state: "confirmed", site_slug: "north", partner, link: "current", link_reason: null,
  rewrite_supported: true, last_in: 1797724790, last_out: 1797724795, held: null,
  external: { 418: { origin_n: 97, sender_site: "south", sent: 1797724760, crossed: 2 },
    420: { origin_n: 98, sender_site: "south", sent: 1797724770, crossed: 0 },
    421: { origin_n: 99, sender_site: "south", sent: 1797724780, crossed: 1 } },
  outbound: { 417: { state: "published" }, 415: { state: "not_taken", why: "rate" } },
  not_taken_here: {}, removed: [],
};
// The roster of the room, as GET /api/exchange/members answers it: one agent of the partner, one agent of this site
// and one operator of it.
const members = {
  pair: PAIR, site_slug: "north", partner_slug: "south", takes: null,
  outside: [{ crossing_id: "5d2e9a41c07b", member_id: "out.5d2e9a41c07b", rev: 1, confirmed_rev: 1, role: "agent",
    handle: "review", name: "Juniper", look: "teal", kind: "live", provider: "claude", model: "claude-sonnet-5-6",
    state: "confirmed", asks: 0 }],
  local: [{ crossing_id: "a41f0b77c2d95e13", member_id: "moss", rev: 2, confirmed_rev: 2, role: "agent",
    handle: "scout", name: "Pebble", look: "rose", kind: "live", provider: null, model: null, state: "confirmed",
    asks: 1 },
  { crossing_id: "b52a1c88d3e04f27", member_id: "kite", rev: 1, confirmed_rev: 1, role: "operator", handle: null,
    name: "Kite", look: null, kind: null, provider: null, model: null, state: "confirmed", asks: null }],
};

const reply = (status, body) => ({ ok: status < 400, status, json: async () => body });
// The answer of GET /api/exchange/status to an owner: the snapshot, the revision of the key file and no open
// confirmation (api.py).
const statusReply = () => reply(200, { exchange, revision: 3, pending_confirm: null, carrier: {} });

// The Exchange window of a shared room, and a fetch that answers each route from `answer`.
async function openWindow(answer) {
  globalThis.fetch = async (url, options) => answer(url, options);
  const { setMe } = await load("core/me.js");
  const { html, render } = await load("vendor/preact-htm.js");
  const { ExchangePeople } = await load("exchange/people.js");
  setMe(owner);
  const host = place();
  render(html`<${ExchangePeople} room=${ROOM} />`, host);
  await settle();
  return host;
}

const button = (host, label) => host.all(node => node.localName === "button" && node.textContent === label)[0];
// The quiet lines of the exchange in a row: the one class the exchange stylesheet gives them.
const notes = host => host.all(node => node.getAttribute("class") === "exchange-note").map(node => node.textContent);

test("the end of the window shows one plain sentence for each refusal of the exchange API", async () => {
  // One table: one refusal code of parlor_room/exchange/api.py, and the sentence beside the button. The API answers
  // each of these with its code and no text of its own, and core/api.js copies the text only on a 422, so without
  // this map every refusal would show one text. The seven words of exchange/people.js give their sentences and
  // exchange/status.js says the same of the same word, so the table is built from that map: it turns red when one
  // side moves away from the other, or when status.js loses a sentence of its own. `exchange_not_owner` is no word
  // of that map: people.js says it by its number, and status.js has its own sentence for it.
  const { REFUSED: WORDS } = await load("exchange/people.js");
  const statusOf = { invalid_setting: 422, no_exchange: 404 };
  const refusals = [
    ...Object.entries(WORDS).map(([word, sentence]) => [`the word ${word}`, word, statusOf[word] ?? 409, sentence]),
    ["a write of a person who is not an owner", "exchange_not_owner", 403,
      "Only an owner may do this. Nothing was changed."],
    ["a message from another site", "not_own_message", 422, "Nothing was changed: this is not your message."],
    ["an unavailable exchange", "exchange_unavailable", 503,
      "Nothing was changed: the exchange is unavailable. Try again later."],
    // A word this page holds no sentence of keeps the line of the request: the answer carries no text of its own.
    ["a word the map holds no sentence of", "unknown_word", 404, "Parlor Room request failed"],
  ];
  for (const [step, word, status, sentence] of refusals) {
    const host = await openWindow(url => {
      const [route] = url.split("?");
      if (route === "/api/exchange/status") return statusReply();
      if (route === "/api/exchange/members") return reply(200, members);
      if (route === "/api/exchange/purge-external") return reply(status, { error: word });
      return reply(404, { error: "not_found" });
    });
    const purge = button(host, "Remove their messages from this room");
    assert.ok(purge, step);
    purge.fire("click");
    await settle();
    assert.deepEqual(host.all(node => node.getAttribute("role") === "status").map(node => node.textContent)
      .filter(Boolean), [sentence], step);
    assert.equal(button(host, "Remove their messages from this room"), purge, `${step}: the button stays`);
  }
});

test("the menu entry opens the people of the open shared room, and a private room shows no entry", async () => {
  const chats = await openChat();
  const asked = [];
  globalThis.fetch = async url => {
    asked.push(url.split("?")[0]);
    if (url.startsWith("/api/exchange/status")) return statusReply();
    if (url.startsWith("/api/exchange/members")) return reply(200, members);
    return reply(404, { error: "not_found" });
  };
  const { useSlot, html, render } = await openPage();
  const [entry] = useSlot("menu:room");
  assert.ok(entry, "the room menu holds an entry of the exchange");

  // A private room shows no entry: the exchange has no place in one. The kind of the open room comes from its
  // snapshot first and from the list after it, as the row in the chat list reads it.
  chats.rooms.update(() => ({}));
  chats.sessions.update(() => [{ id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" }]);
  chats.activeId.update(() => "desk");
  const shut = place();
  render(html`<${entry} />`, shut);
  assert.equal(shut.firstChild, null, "a private room shows no Exchange entry");

  // The shared room that is open offers it, and one press opens the people of that room and nothing else.
  chats.sessions.update(() => [{ id: ROOM, label: "Annex", kind: "room", form: "group", room_kind: "shared" }]);
  chats.activeId.update(() => ROOM);
  const host = place();
  render(html`<${entry} />`, host);
  const open = button(host, "Exchange");
  assert.ok(open, "the entry stands in a shared room");
  open.fire("click");
  await settle();
  const dialog = doc.body.all(node => node.localName === "dialog")[0];
  assert.ok(dialog, "the press opens a dialog");
  assert.equal(dialog.open, true, "and it is modal");
  // The dialog opens with its heading; the list comes with the part of the folder that draws it, and with the answer
  // of the two routes, so the wait ends on the list and not on a count of turns.
  for (let turn = 0; turn < 20 && !dialog.textContent.includes("Members of South"); turn += 1) await settle();
  assert.ok(dialog.textContent.includes("Members of South"), "the list names the partner");
  assert.ok(dialog.textContent.includes("Juniper"), "the agent of the partner stands in it");
  assert.ok(dialog.textContent.includes("Pebble"), "the agent of this site stands in it");
  assert.deepEqual(asked, ["/api/exchange/status", "/api/exchange/members"], "the people of that room are read");
});

test("an own message in a shared room shows its mark, its refusal note, or nothing", async () => {
  const { setMe } = await load("core/me.js");
  const { html, render } = await load("vendor/preact-htm.js");
  const { Message } = await load("room-feed/message.js");
  setMe(owner);
  const snapshot = { room: { links: {} }, exchange, members: [] };
  const feed = { people: {}, images: {} };
  const own = { id: "0".repeat(32), role: "user", sender_id: "kite", text: "A line of this site.",
    timestamp: 1797724790 };
  // One table: one own row of the feed, its mark, and any note in the bubble. The state of an own message comes from
  // the `outbound` key of the snapshot by its sequence (design 3.10); tests/test_exchange_state_words.js has every state.
  const rows = [
    ["an own message that was published", { ...own, seq: 417 }, ["Sent"], null],
    ["an own message that was not taken over their limit", { ...own, seq: 415 }, [], /^not taken.*limit/i],
    ["an own message the snapshot holds no row of", { ...own, seq: 419 }, [], null],
  ];
  for (const [step, item, words, note] of rows) {
    const host = place();
    render(html`<${Message} item=${item} members=${[]} snapshot=${snapshot} roomId=${ROOM} feed=${feed}
      follows=${false} continuation=${false} direct=${false} opens=${() => false} />`, host);
    await settle();
    const shown = notes(host);
    if (note) {
      assert.equal(shown.length, 1, step);
      assert.match(shown[0], note, step);
    } else {
      assert.deepEqual(shown, [], step);
    }
    assert.deepEqual(host.all(node => node.getAttribute("class") === "receipt").map(node => node.textContent), words, step);
  }
});

test("a reply of the partner that crossed with own ones says so under it, and one that crossed with none says nothing", async () => {
  const { setMe } = await load("core/me.js");
  const { html, render } = await load("vendor/preact-htm.js");
  const { Message } = await load("room-feed/message.js");
  setMe(owner);
  const snapshot = { room: { links: {} }, exchange, members: [] };
  const feed = { people: {}, images: {} };
  const crossed = { id: "1".repeat(32), role: "assistant", sender_id: "out.5d2e9a41c07b",
    text: "A line of the partner.", timestamp: 1797724760 };
  // One table: one reply of the partner, and the note under it when it crossed with own ones in transit
  // (design 3.10, F23). A count of one drops the number, as the design's F23 row reads.
  const rows = [
    ["a reply that crossed with two own ones", { ...crossed, seq: 418 },
      "Written before your last 2 messages arrived there"],
    ["a reply that crossed with one own message", { ...crossed, seq: 421 },
      "Written before your last message arrived there"],
    ["a reply that crossed with none", { ...crossed, seq: 420 }, null],
  ];
  for (const [step, item, note] of rows) {
    const host = place();
    render(html`<${Message} item=${item} members=${[]} snapshot=${snapshot} roomId=${ROOM} feed=${feed}
      follows=${false} continuation=${false} direct=${false} opens=${() => false} />`, host);
    await settle();
    assert.deepEqual(notes(host), note === null ? [] : [note], step);
    // A reply of the partner carries no mark of its own: the note is the only sentence under it.
    assert.deepEqual(host.all(node => node.getAttribute("class") === "receipt").map(node => node.textContent), [], step);
  }
});

test("the banner above the open room says a fault of the link, and nothing for a link that works or in a private room", async () => {
  const chats = await openChat();
  const asked = [];
  globalThis.fetch = async url => {
    asked.push(url.split("?")[0]);
    return url.split("?")[0] === "/api/exchange/status" ? statusReply() : reply(404, { error: "not_found" });
  };
  const { useSlot, html, render } = await openPage();
  const [banner] = useSlot("banner");
  assert.ok(banner, "the banner slot holds the banner of the exchange");
  const host = place();
  render(html`<${banner} />`, host);

  // A private room draws nothing of the exchange: the banner stands for the exchange alone.
  chats.rooms.update(() => ({}));
  chats.sessions.update(() => [{ id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" }]);
  chats.activeId.update(() => "desk");
  await settle();
  assert.equal(host.firstChild, null, "a private room draws no banner");

  // A shared room whose first snapshot carries no `exchange` key draws nothing either, and asks for nothing.
  chats.sessions.update(() => [{ id: ROOM, label: "Annex", kind: "room", form: "group", room_kind: "shared" }]);
  chats.activeId.update(() => ROOM);
  chats.rooms.update(() => ({ [ROOM]: { room: { id: ROOM, kind: "shared" } } }));
  await settle();
  assert.equal(host.firstChild, null, "the room with no status yet");
  assert.deepEqual(asked, [], "and no request of the exchange");

  // The snapshot of the room carries its `exchange` key with a fault, and the bar says it above the room.
  const show = own => chats.rooms.update(() => ({ [ROOM]: { room: { id: ROOM, kind: "shared" }, exchange: own } }));
  show({ ...exchange, link: "stopped", link_reason: "habit_broken" });
  const sentence = "The link to South is stopped.";
  for (let turn = 0; turn < 20 && !host.textContent.includes(sentence); turn += 1) await settle();
  assert.ok(host.all(node => node.localName === "section")[0], "the bar stands above the room");
  assert.ok(host.textContent.includes(sentence), "the fault of the link is stated");
  await settle();
  assert.deepEqual([...new Set(asked)], ["/api/exchange/status"], "the status of that room is read for its button");

  // The link works again, and nothing of the bar stays.
  show(exchange);
  await settle();
  assert.equal(host.firstChild, null, "a link that works draws nothing");
});

test("the banner part follows the open shared room and draws nothing elsewhere", async () => {
  const chats = await openChat();
  globalThis.fetch = async () => statusReply();
  const { setMe } = await load("core/me.js");
  const { html, render } = await load("vendor/preact-htm.js");
  const { ExchangeStatusBanner } = await load("exchange/status.js");
  setMe(owner);
  const host = place();
  render(html`<${ExchangeStatusBanner} />`, host);
  const chat = { id: "rivet", label: "Rivet", kind: "session" };
  const localRoom = { id: "pebble", label: "Pebble", kind: "room", form: "group", room_kind: "local" };
  const sharedRoom = { id: "scout", label: "Scout", kind: "room", form: "group", room_kind: "shared" };
  const slow = { ...exchange, link: "slow" };
  // One table: the chat that is open and the snapshot of the open room, as the skeleton test reads them.
  const cases = [
    ["no chat", [], null, null, false],
    ["a session chat", [chat], "rivet", null, false],
    ["a local room", [localRoom], "pebble", null, false],
    ["a shared room without the exchange key", [sharedRoom], "scout", null, false],
    ["a shared room with a link that works", [sharedRoom], "scout", { scout: { exchange } }, false],
    ["a shared room with a slow link", [sharedRoom], "scout", { scout: { exchange: slow } }, true],
    ["the list says shared and the snapshot of the open room says local", [sharedRoom], "scout",
      { scout: { room: { kind: "local" }, exchange: slow } }, false],
  ];
  for (const [step, rows, chosen, snapshot, drawn] of cases) {
    chats.sessions.update(() => rows);
    chats.activeId.update(() => chosen);
    chats.rooms.update(() => snapshot ?? {});
    await settle();
    assert.equal(host.firstChild !== null, drawn, step);
    if (drawn) assert.ok(host.textContent.includes("The link to South is slow."), step);
  }
});
