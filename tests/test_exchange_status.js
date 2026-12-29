// The link status, the receipts, the limits, the habit stop and the cut of the exchange room in the page
// (docs/designs/v05-exchange-room.md, section 7, task 26). The shared names come from parlor_room/exchange/records.py
// and parlor_room/exchange/retention.py; the data is the contract fixture that tests/exchange_fakes.py reads. Every site,
// name and text is invented, every request stays inside the test, and no test connects to a remote host.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { execFileSync } = require("node:child_process");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { FakeNode, fakeDocument, settle } = require("./test_device_prefs.js");
const { web } = require("./web_source.js");

globalThis.requestAnimationFrame = callback => setTimeout(callback, 0);
globalThis.cancelAnimationFrame = clearTimeout;

const root = path.join(__dirname, "..");
const load = name => import(pathToFileURL(path.join(web, name)).href);

// The shared names of the page module, taken from the files that own them, in one python run as web_source.js does:
// the tuples of records.py, the removal words of retention.py, and the fixture that tests/exchange_fakes.py reads.
const shared = JSON.parse(execFileSync("python3", ["-I", "-c", [
  "import json, sys",
  "sys.path.insert(0, sys.argv[1])",
  "sys.path.insert(0, sys.argv[2])",
  "from parlor_room.exchange import records",
  "from parlor_room.exchange.retention import REMOVED",
  "import exchange_fakes",
  "print(json.dumps({",
  "    'link_words': list(records.LINK_WORDS),",
  "    'link_reasons': list(records.LINK_REASONS),",
  "    'outbox_states': list(records.OUTBOX_STATES),",
  "    'not_sent': records.NOT_SENT,",
  "    'unsent_reasons': list(records.UNSENT_REASONS),",
  "    'not_taken_reasons': list(records.NOT_TAKEN_REASONS),",
  "    'held_reasons': list(records.HELD_REASONS),",
  "    'hold_actions': list(records.HOLD_ACTIONS),",
  "    'unskippable': list(records.UNSKIPPABLE),",
  "    'fetch_pack_bytes': records.FETCH_PACK_BYTES,",
  "    'removed_words': REMOVED,",
  "    'fixture': exchange_fakes.FIXTURE,",
  "}))",
].join("\n"), root, path.join(root, "tests")], { encoding: "utf8" }));

const fixture = shared.fixture;
const ROOM = fixture.room;
const PARTNER_LABEL = fixture.snapshot.partner.label;   // "South"
const owner = { account: "kite", role: "owner", capabilities: ["read", "administer"] };
const viewer = { account: "moss", role: "viewer", capabilities: ["read"] };
const response = (status, body = {}) => ({ ok: status === 200, status, json: async () => body });

// The answers of the routes the panel uses, from tables a test can change: `fail` names the route that refuses.
// As in api.py, a write with another revision than the current one is refused, and a cut raises the revision.
function answers({ snapshot = fixture.snapshot, revision = 3, cut = { state: "cut" }, removed = 2, hold = {},
  fail = null } = {}) {
  return async (url, options) => {
    const [route] = url.split("?");
    if (route === "/api/exchange/status") {
      return response(200, { exchange: snapshot, revision, pending_confirm: null, carrier: {} });
    }
    if (fail && route === fail) return response(503, { error: "exchange_unavailable" });
    if (JSON.parse(options.body).revision !== revision) return response(409, { error: "stale_revision" });
    if (route === "/api/exchange/cut") {
      revision += 1;
      return response(200, cut);
    }
    if (route === "/api/exchange/purge-external") return response(200, { removed });
    if (route === "/api/exchange/hold") return response(200, hold);
    return response(404, { error: "not_found" });
  };
}

// One tab with the panel drawn for `person`, and a fetch that answers from `answer` and keeps every request.
async function start(person, answer, exchange = fixture.snapshot) {
  const doc = fakeDocument([["div", "status"]]);
  const asked = [];
  Object.assign(globalThis, { document: doc, fetch: async (url, options) => {
    asked.push([url, options.method ?? "GET", options.body]);
    return answer(url, options);
  } });
  const { setMe } = await load("core/me.js");
  const { html, render } = await load("vendor/preact-htm.js");
  const { ExchangeStatus } = await load("exchange/status.js");
  setMe(person);
  const host = doc.getElementById("status");
  const mayWrite = person.capabilities.includes("administer");
  // `draw` keeps the panel of one tab mounted while the open room or the snapshot changes, as the banner does.
  const draw = (own = exchange, room = ROOM) => {
    render(html`<${ExchangeStatus} roomId=${room} exchange=${own} owner=${mayWrite} />`, host);
  };
  draw();
  await settle();
  return { host, asked, draw, end: async () => { render(null, host); await settle(); } };
}

const button = (host, label) => host.all(node => node.localName === "button" && node.textContent === label)[0];
const posts = (asked, route) => asked.filter(([url, method]) => method === "POST" && url.split("?")[0] === route);
const bodies = (asked, route) => posts(asked, route).map(([, , body]) => JSON.parse(body));
// The lines the panel states as text of their own: a <p> with no element inside, so a button label never counts as
// a line (the idle "Cut off" button and the "Cut off" line are not the same thing).
const plainLines = host => host.all(node => node.localName === "p" && node.all(one => one.localName !== null).length === 0)
  .map(node => node.textContent);
// A write button is shut until the revision arrives: Preact may keep the `disabled` prop as a property or as an
// attribute, so the check reads both places. It turns red when the binding is taken out or turned around,
// whatever place the prop lands in.
const shut = node => node.disabled === true || node.getAttribute("disabled") === "true";

test("the page module holds the shared words of records.py, word for word", async () => {
  const status = await load("exchange/status.js");
  assert.deepEqual(status.LINK_WORDS, shared.link_words);
  assert.deepEqual(status.LINK_REASONS, shared.link_reasons);
  assert.deepEqual(status.OUTBOX_STATES, shared.outbox_states);
  assert.equal(status.NOT_SENT, shared.not_sent);
  assert.deepEqual(status.UNSENT_REASONS, shared.unsent_reasons);
  assert.deepEqual(status.NOT_TAKEN_REASONS, shared.not_taken_reasons);
  assert.deepEqual(status.HELD_REASONS, shared.held_reasons);
  assert.deepEqual(status.HOLD_ACTIONS, shared.hold_actions);
  assert.deepEqual(status.UNSKIPPABLE, shared.unskippable);
  assert.equal(status.FETCH_PACK_MIB * 1024 * 1024, shared.fetch_pack_bytes);
  assert.equal(status.REMOVED_WORDS, shared.removed_words);
});

test("the page module reads no members: the table and the meta key stay on the server side", async () => {
  // Members are read only through Roster.members(), active() and confirmed() (roster.py): the partner's
  // confirmation of our members stands in room_meta, and the table alone shows each of our members as not
  // confirmed, so a reader of the table would refuse every local sender. This card's module reads no members at
  // all — it draws the link, the receipts, the hold and the cut — and names neither the table nor the meta key.
  // The guard turns red if a later edit gives the page a member read of its own instead of the API.
  const source = fs.readFileSync(path.join(web, "exchange/status.js"), "utf8");
  assert.doesNotMatch(source, /exchange_members|room_meta/);
});

test("every link word and every link_reason has its line", async () => {
  const { linkLine, reasonNotice } = await load("exchange/status.js");
  // One table: each word of records.LINK_WORDS. `cut` is said as the task words; the others as "Link: <word>".
  const lines = {
    current: "Link: current", slow: "Link: slow", away: "Link: away", held: "Link: held",
    stopped: "Link: stopped", cut: "Cut off", pending: "Link: pending",
  };
  assert.deepEqual(shared.link_words, Object.keys(lines), "the table holds every link word");
  for (const word of shared.link_words) assert.equal(linkLine(word), lines[word], word);
  assert.equal(linkLine(null), null);
  assert.equal(linkLine("nonsense"), null, "a word the contract does not have draws no line");

  // One table: each reason of records.LINK_REASONS, with the partner's label from the fixture.
  const notices = {
    too_large: "Link paused: repository fetch exceeded the 32 MiB size limit.",
    force_refused: "Clean-up rewrite refused by repository rules: chat goes on, and old messages stay longer on your branch.",
    habit_broken: `Stopped: an unexpected commit appeared on your branch, or ${PARTNER_LABEL}'s message numbers `
      + "jumped back. The carrier stops until the owner inspects and clears the stop or cuts the pairing.",
    secret_blocked: "Stopped: the carrier blocked a push that looked like a secret. Nothing was sent.",
  };
  assert.deepEqual(shared.link_reasons, Object.keys(notices), "the table holds every link_reason");
  for (const reason of shared.link_reasons) {
    assert.equal(reasonNotice(reason, PARTNER_LABEL), notices[reason], reason);
  }
  // The promise of the task inside the reasons: the pack limit, the longer stay, the stop, the secret.
  assert.match(notices.too_large, /32 MiB/);
  assert.match(notices.force_refused, /old messages stay longer/);
  assert.match(notices.habit_broken, /^Stopped:/);
  assert.match(notices.secret_blocked, /secret/);
  assert.equal(reasonNotice(null), null);
  assert.equal(reasonNotice("nonsense", PARTNER_LABEL), null);
});

test("every state of an own message has its line", async () => {
  const { outboundLine } = await load("exchange/status.js");
  // One table: each state of records.OUTBOX_STATES but `not_taken`, which has its reasons below.
  const states = { queued: "Queued", published: "Published", taken: "Taken", unconfirmed: "Not confirmed" };
  assert.deepEqual(shared.outbox_states.filter(state => state !== "not_taken"), Object.keys(states));
  for (const [state, line] of Object.entries(states)) {
    assert.equal(outboundLine({ state }, PARTNER_LABEL), line, state);
  }
  // `unconfirmed` says "not confirmed" and infers no failure (design section 3.10).
  assert.equal(outboundLine({ state: "unconfirmed" }), "Not confirmed");

  // Each reason of records.NOT_TAKEN_REASONS: the named ways of design 3.10, and a plain "Not taken" for the rest.
  const ways = {
    rate: "Not taken: over their limit", paused: "Not taken: paused there", muted: "Not taken: muted there",
    window: "Not taken: outside their hours", late: "Not taken: too late",
    unknown_member: "Not taken: not confirmed there",
  };
  for (const reason of shared.not_taken_reasons) {
    const line = outboundLine({ state: "not_taken", why: reason }, PARTNER_LABEL);
    assert.ok(line, reason);
    assert.equal(line, ways[reason] ?? "Not taken", reason);
  }
  // `not_sent` (records.NOT_SENT) with each reason of records.UNSENT_REASONS (F32, F39).
  assert.equal(outboundLine({ state: "not_sent", why: "secret" }), "Not sent: looked like a secret; stayed local");
  assert.equal(outboundLine({ state: "not_sent", why: "unsupported" }, PARTNER_LABEL),
    "Not sent: South's release does not read this");
  for (const reason of shared.unsent_reasons) assert.ok(outboundLine({ state: "not_sent", why: reason }), reason);
  assert.equal(outboundLine({ state: "not_sent" }), "Not sent: it stayed local");
  assert.equal(outboundLine({ state: "nonsense" }), null);
  assert.equal(outboundLine(null), null);
});

test("a crossed row says how many own messages arrived after it was written (F23)", async () => {
  const { crossedLine, outboundLine } = await load("exchange/status.js");
  assert.equal(crossedLine(0), null);
  assert.equal(crossedLine(null), null);
  assert.equal(crossedLine(1), "Written before your last message arrived there");
  assert.equal(crossedLine(2), "Written before your last 2 messages arrived there");
  assert.equal(crossedLine(9), "Written before your last 9 messages arrived there");
  // The contract fixture's own rows: the external row of 418 crossed 2; the outbound of 417 was published and the
  // one of 415 was not taken over the limit.
  const snapshot = fixture.snapshot;
  assert.equal(crossedLine(snapshot.external["418"].crossed), "Written before your last 2 messages arrived there");
  assert.equal(outboundLine(snapshot.outbound["417"], PARTNER_LABEL), "Published");
  assert.equal(outboundLine(snapshot.outbound["415"], PARTNER_LABEL), "Not taken: over their limit");
});

test("the held banner names the reason, offers Fetch again and Skip, and skips no newer format", async () => {
  const status = await load("exchange/status.js");
  // One table: each reason of records.HELD_REASONS, its words, and whether Skip is offered
  // (records.UNSKIPPABLE decides, as api.py hold keeps it).
  const words = {
    too_large: "Held: a message from South exceeded the size limit",
    bad_mac: "Held: a message from South failed its check",
    fork: "Held: South sent two different messages with one number",
    newer_format: "Held: South uses a newer format; update this site",
  };
  assert.deepEqual(shared.held_reasons, Object.keys(words), "the table holds every held reason");
  for (const why of shared.held_reasons) {
    assert.equal(status.heldNotice({ origin: fixture.snapshot.partner.site, epoch: 1, n: 98, why }, PARTNER_LABEL),
      words[why], why);
    assert.equal(status.heldSkippable(why), !shared.unskippable.includes(why), why);
  }
  assert.equal(status.heldNotice(null), null);
  assert.equal(status.heldNotice({ why: "nonsense" }, PARTNER_LABEL), "Held: a message from South could not be taken");

  // The drawn banner, for each reason: the words, the two buttons, and the bodies they send (design 3.12 hold).
  const held = { origin: fixture.snapshot.partner.site, epoch: 1, n: 98 };
  for (const why of shared.held_reasons) {
    const skip = !shared.unskippable.includes(why);
    const snapshot = { ...fixture.snapshot, link: "held", held: { ...held, why } };
    const page = await start(owner, answers({ snapshot }), snapshot);
    assert.ok(page.host.textContent.includes(words[why]), why);
    assert.ok(button(page.host, "Fetch again"), why);
    assert.equal(Boolean(button(page.host, "Skip")), skip, why);
    button(page.host, "Fetch again").fire("click");
    await settle();
    const sent = bodies(page.asked, "/api/exchange/hold");
    const want = why => ({ room: ROOM, pair: fixture.pair, origin: held.origin, epoch: held.epoch,
      held_n: held.n, action: why, revision: 3 });
    assert.deepEqual(sent, [want("again")], why);
    if (skip) {
      button(page.host, "Skip").fire("click");
      await settle();
      assert.deepEqual(bodies(page.asked, "/api/exchange/hold").slice(1), [want("skip")], why);
    }
    await page.end();
  }
});

test("the habit stop shows its banner and Clear the stop; a blocked push shows its notice only", async () => {
  // habit_broken (F33): the stop banner, and the owner's clearing of it (3.10, resume_habit).
  const stopped = { ...fixture.snapshot, link: "stopped", link_reason: "habit_broken" };
  const page = await start(owner, answers({ snapshot: stopped }), stopped);
  assert.ok(page.host.textContent.includes("Link: stopped"));
  assert.ok(page.host.textContent.includes(`Stopped: an unexpected commit appeared on your branch, or ${PARTNER_LABEL}'s message numbers jumped back`));
  const clear = button(page.host, "Clear the stop");
  assert.ok(clear);
  clear.fire("click");
  await settle();
  assert.deepEqual(bodies(page.asked, "/api/exchange/hold"),
    [{ room: ROOM, pair: fixture.pair, held_n: null, action: "resume_habit", revision: 3 }]);
  await page.end();

  // secret_blocked (F39): the notice says the carrier blocked a push that looked like a secret and that nothing
  // was sent; no button is offered, and the text of a matched secret is never named (C5.5).
  const blocked = { ...fixture.snapshot, link: "stopped", link_reason: "secret_blocked" };
  const other = await start(owner, answers({ snapshot: blocked }), blocked);
  assert.ok(other.host.textContent.includes("Stopped: the carrier blocked a push that looked like a secret. Nothing was sent."));
  assert.equal(button(other.host, "Clear the stop"), undefined);
  assert.equal(button(other.host, "Fetch again"), undefined);
  assert.equal(button(other.host, "Skip"), undefined);
  await other.end();
});

test("the cut asks once, shows Cut off, and keeps Remove external messages after it", async () => {
  const page = await start(owner, answers());
  // The button is there before the cut.
  assert.ok(button(page.host, "Cut off"));
  // The first press asks once: the question, and no request.
  button(page.host, "Cut off").fire("click");
  await settle();
  assert.ok(page.host.textContent.includes(`Cut off ${PARTNER_LABEL}? Nothing is sent about it`));
  assert.deepEqual(posts(page.asked, "/api/exchange/cut"), []);
  // Cancel puts the question away.
  button(page.host, "Cancel").fire("click");
  await settle();
  assert.equal(page.host.textContent.includes(`Cut off ${PARTNER_LABEL}?`), false);
  // The second ask confirms: one write, and a double press sends one request.
  button(page.host, "Cut off").fire("click");
  await settle();
  const confirm = button(page.host, "Cut off");
  assert.ok(confirm);
  confirm.fire("click");
  confirm.fire("click");
  await settle();
  assert.deepEqual(bodies(page.asked, "/api/exchange/cut"), [{ room: ROOM, revision: 3 }]);
  // The answer shows "Cut off" (F11, F28) as a line of its own, and the question and its buttons are gone.
  assert.ok(plainLines(page.host).includes("Cut off"));
  assert.equal(button(page.host, "Cut off"), undefined);
  assert.equal(button(page.host, "Cancel"), undefined);
  // Remove external messages stays available after the cut (C4.4) and works (5.4), with the revision the cut raised.
  const purge = button(page.host, "Remove external messages");
  assert.ok(purge);
  purge.fire("click");
  await settle();
  assert.deepEqual(bodies(page.asked, "/api/exchange/purge-external"), [{ room: ROOM, revision: 4 }]);
  assert.ok(page.host.textContent.includes("Removed from the room here: 2 messages. Nothing was sent to South."));
  await page.end();
});

test("a new pairing after a cut ends the local Cut off word (3.11)", async () => {
  const page = await start(owner, answers());
  button(page.host, "Cut off").fire("click");
  await settle();
  button(page.host, "Cut off").fire("click");
  await settle();
  assert.ok(plainLines(page.host).includes("Cut off"));
  // The two owners pair again: a new pair ID, and the next snapshot is not cut. The local "Cut off" line ends,
  // and the cut is offered again.
  const again = { ...fixture.snapshot, link: "pending", pair: "1111222233334444" };
  const reads = () => page.asked.filter(([url]) => url.startsWith("/api/exchange/status")).length;
  const before = reads();
  page.draw(again);
  await settle();
  assert.equal(reads(), before + 1, "a new pairing has a new revision, so the panel reads it");
  assert.ok(plainLines(page.host).includes("Link: pending"));
  assert.equal(plainLines(page.host).includes("Cut off"), false);
  assert.ok(button(page.host, "Cut off"));
  await page.end();
});

test("the wording is the room's removal words and never 'erased'", async () => {
  const status = await load("exchange/status.js");
  // The module holds the removal words of retention.py, and its lines use them.
  assert.equal(status.REMOVED_WORDS, shared.removed_words);
  assert.equal(status.purgeLine(1, PARTNER_LABEL), "Removed from the room here: 1 message. Nothing was sent to South.");
  assert.equal(status.purgeLine(3, PARTNER_LABEL), "Removed from the room here: 3 messages. Nothing was sent to South.");
  assert.equal(status.purgeLine(0, PARTNER_LABEL), "Removed from the room here: 0 messages. Nothing was sent to South.");
  for (const line of [status.purgeLine(0), status.purgeLine(2), status.cutQuestion(), status.REMOVED_WORDS]) {
    assert.doesNotMatch(line, /erased/i);
  }
  // The drawn panel says the same: after a cut, the removal keeps its words.
  const page = await start(owner, answers());
  button(page.host, "Cut off").fire("click");
  await settle();
  button(page.host, "Cut off").fire("click");
  await settle();
  button(page.host, "Remove external messages").fire("click");
  await settle();
  assert.ok(page.host.textContent.includes("Removed from the room here: 2 messages. Nothing was sent to South."));
  assert.doesNotMatch(page.host.textContent, /erased/i);
  await page.end();
});

test("a refused removal keeps its button and says the refusal", async () => {
  const page = await start(owner, answers({ fail: "/api/exchange/purge-external" }));
  const purge = button(page.host, "Remove external messages");
  assert.ok(purge);
  purge.fire("click");
  await settle();
  assert.equal(button(page.host, "Remove external messages"), purge, "the button stays");
  assert.ok(page.host.textContent.includes("Nothing was changed: the exchange is unavailable. Try again later."));
  await page.end();
});

test("a write stays shut until the revision arrives, and goes once it has", async () => {
  // The revision of the key file comes with GET /api/exchange/status, owner only; api.py refuses a write that
  // does not carry the current revision as stale (409). Until the revision arrives every write button is shut
  // (disabled) and `write` itself refuses, so a press cannot send {revision: null}. FakeNode fires a disabled
  // button like any other (test_device_prefs.js, `fire`), so the guard is what the press meets.
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  const asked = [];
  const doc = fakeDocument([["div", "status"]]);
  Object.assign(globalThis, { document: doc, fetch: async (url, options) => {
    asked.push([url, options.method ?? "GET", options.body]);
    const [route] = url.split("?");
    if (route === "/api/exchange/status") {
      await gate;
      return response(200, { exchange: fixture.snapshot, revision: 3, pending_confirm: null, carrier: {} });
    }
    if (route === "/api/exchange/purge-external") return response(200, { removed: 2 });
    return response(404, { error: "not_found" });
  } });
  const { setMe } = await load("core/me.js");
  const { html, render } = await load("vendor/preact-htm.js");
  const { ExchangeStatus } = await load("exchange/status.js");
  setMe(owner);
  const host = doc.getElementById("status");
  render(html`<${ExchangeStatus} roomId=${ROOM} exchange=${fixture.snapshot} owner=${true} />`, host);
  await settle();   // the status request is still out: the revision is still missing
  const purge = button(host, "Remove external messages");
  assert.ok(purge);
  assert.ok(shut(purge), "the button is shut while the revision is missing");
  purge.fire("click");
  await settle();
  assert.deepEqual(posts(asked, "/api/exchange/purge-external"), [], "the press of a shut button sends nothing");
  release();
  await settle();
  button(host, "Remove external messages").fire("click");
  await settle();
  assert.deepEqual(bodies(asked, "/api/exchange/purge-external"), [{ room: ROOM, revision: 3 }]);
  assert.ok(!shut(button(host, "Remove external messages")), "the button opens when the revision arrives");
});

test("a room switch takes the question, the cut and a note away", async () => {
  // The banner keeps one panel mounted when the open room changes between two shared rooms. Every local word of
  // one room is no word of another: the question of the cut, the "Cut off" line, and a removal note.
  const second = { ...fixture.snapshot, partner: { ...fixture.snapshot.partner, label: "North" } };
  const third = { ...fixture.snapshot, partner: { ...fixture.snapshot.partner, label: "Kite" } };
  const page = await start(owner, answers());
  button(page.host, "Cut off").fire("click");
  await settle();
  assert.ok(page.host.textContent.includes("Cut off South? Nothing is sent about it"));
  page.draw(second, "second-room");
  await settle();
  assert.equal(page.host.textContent.includes("Cut off South?"), false, "the question is the old room's");
  assert.ok(button(page.host, "Cut off"), "the new room offers its own cut");
  button(page.host, "Cut off").fire("click");
  await settle();
  button(page.host, "Cut off").fire("click");
  await settle();
  assert.ok(plainLines(page.host).includes("Cut off"));
  page.draw(third, "third-room");
  await settle();
  assert.equal(plainLines(page.host).includes("Cut off"), false, "the cut is the old room's");
  assert.ok(plainLines(page.host).includes("Link: current"));
  button(page.host, "Remove external messages").fire("click");
  await settle();
  assert.ok(page.host.textContent.includes("Removed from the room here: 2 messages"));
  page.draw(fixture.snapshot, "fourth-room");
  await settle();
  assert.equal(page.host.textContent.includes("Removed from the room here"), false, "the note is the old room's");
  await page.end();
});

test("a late answer of one room is no word of another", async () => {
  // A write that is still out when the room changes carries the old room's token, so its answer and its error
  // land in no room (the pattern of hosts/host-list.js, "a late answer cannot reveal hosts after the owner
  // changes"). Without it the late cut would show "Cut off" in the new, uncut room, and the late removal would
  // put a note of the old room into the new one.
  let releaseCut;
  const cutGate = new Promise(resolve => { releaseCut = resolve; });
  let releasePurge;
  const purgeGate = new Promise(resolve => { releasePurge = resolve; });
  const asked = [];
  const doc = fakeDocument([["div", "status"]]);
  Object.assign(globalThis, { document: doc, fetch: async (url, options) => {
    const [route] = url.split("?");
    asked.push([url, options.method ?? "GET", options.body]);
    if (route === "/api/exchange/status") {
      return response(200, { exchange: fixture.snapshot, revision: 3, pending_confirm: null, carrier: {} });
    }
    if (route === "/api/exchange/cut") { await cutGate; return response(200, { state: "cut" }); }
    if (route === "/api/exchange/purge-external") { await purgeGate; return response(200, { removed: 2 }); }
    return response(404, { error: "not_found" });
  } });
  const { setMe } = await load("core/me.js");
  const { html, render } = await load("vendor/preact-htm.js");
  const { ExchangeStatus } = await load("exchange/status.js");
  setMe(owner);
  const host = doc.getElementById("status");
  const second = { ...fixture.snapshot, partner: { ...fixture.snapshot.partner, label: "North" } };
  const third = { ...fixture.snapshot, partner: { ...fixture.snapshot.partner, label: "Kite" } };
  const draw = (room, own) => render(html`<${ExchangeStatus} roomId=${room} exchange=${own} owner=${true} />`, host);
  draw(ROOM, fixture.snapshot);
  await settle();
  // The cut of the first room is confirmed, and its answer is still out.
  button(host, "Cut off").fire("click");
  await settle();
  button(host, "Cut off").fire("click");
  await settle();
  assert.equal(posts(asked, "/api/exchange/cut").length, 1);
  // The room changes before the answer lands: the new room draws no word of the old room's cut.
  draw("second-room", second);
  await settle();
  releaseCut();
  await settle();
  assert.equal(plainLines(host).includes("Cut off"), false, "the late cut is the old room's");
  assert.ok(plainLines(host).includes("Link: current"));
  assert.ok(button(host, "Cut off"), "the new room offers its own cut");
  // The same for a removal note of the second room, landing after a further switch.
  button(host, "Remove external messages").fire("click");
  await settle();
  assert.equal(posts(asked, "/api/exchange/purge-external").length, 1);
  draw("third-room", third);
  await settle();
  // The removal that is still out for the second room holds back no cut of the third.
  button(host, "Cut off").fire("click");
  await settle();
  button(host, "Cut off").fire("click");
  await settle();
  assert.equal(bodies(asked, "/api/exchange/cut").at(-1).room, "third-room");
  releasePurge();
  await settle();
  assert.equal(host.textContent.includes("Removed from the room here"), false, "the late note is the old room's");
});

test("the revision of one room is no revision of another, and no late answer revives it", async () => {
  // api.py refuses a write with a stale revision (409). The revision belongs to one room's key file: a room
  // switch takes it away until the new room's own GET answers, and a late answer of the old room — its GET was
  // still out across the switch — revives no revision (the `live` cleanup of the revision effect).
  const gates = [];
  const asked = [];
  const doc = fakeDocument([["div", "status"]]);
  Object.assign(globalThis, { document: doc, fetch: async (url, options) => {
    const [route, query] = url.split("?");
    asked.push([url, options.method ?? "GET", options.body]);
    if (route === "/api/exchange/status") {
      const room = new URLSearchParams(query ?? "").get("room");
      let release;
      const gate = new Promise(resolve => { release = resolve; });
      gates.push({ room, release });
      await gate;
      return response(200, { exchange: fixture.snapshot, revision: room === ROOM ? 3 : 7,
        pending_confirm: null, carrier: {} });
    }
    if (route === "/api/exchange/purge-external") return response(200, { removed: 2 });
    return response(404, { error: "not_found" });
  } });
  const { setMe } = await load("core/me.js");
  const { html, render } = await load("vendor/preact-htm.js");
  const { ExchangeStatus } = await load("exchange/status.js");
  setMe(owner);
  const host = doc.getElementById("status");
  const second = { ...fixture.snapshot, partner: { ...fixture.snapshot.partner, label: "North" } };
  const draw = (room, own) => render(html`<${ExchangeStatus} roomId=${room} exchange=${own} owner=${true} />`, host);
  draw(ROOM, fixture.snapshot);
  await settle();
  gates[0].release();            // the first room answers revision 3
  await settle();
  // The switch takes the revision away: until the new room answers, no write can go with the old number.
  draw("second-room", second);
  await settle();
  button(host, "Remove external messages").fire("click");
  await settle();
  assert.deepEqual(posts(asked, "/api/exchange/purge-external"), [], "the old room's revision is no revision here");
  gates[1].release();            // the new room answers revision 7
  await settle();
  button(host, "Remove external messages").fire("click");
  await settle();
  assert.deepEqual(bodies(asked, "/api/exchange/purge-external"), [{ room: "second-room", revision: 7 }]);
  gates[2].release();            // the read that follows the write
  await settle();
  // A late answer of the first room revives no revision of the new one.
  draw(ROOM, fixture.snapshot);  // gates[3]: the first room's GET, still out
  await settle();
  draw("second-room", second);   // gates[4]: back to the new room
  await settle();
  gates[4].release();            // the new room answers revision 7 again
  await settle();
  gates[3].release();            // the old room's answer lands late
  await settle();
  button(host, "Remove external messages").fire("click");
  await settle();
  assert.equal(posts(asked, "/api/exchange/purge-external").length, 2);
  assert.deepEqual(bodies(asked, "/api/exchange/purge-external").at(-1), { room: "second-room", revision: 7 });
});

test("a viewer reads the link and the notices but presses nothing", async () => {
  const snapshot = { ...fixture.snapshot, link: "held",
    held: { origin: fixture.snapshot.partner.site, epoch: 1, n: 98, why: "bad_mac" } };
  const page = await start(viewer, answers({ snapshot }), snapshot);
  assert.ok(page.host.textContent.includes("Link: held"));
  assert.ok(page.host.textContent.includes("Held: a message from South failed its check"));
  // The owner's controls are absent, and the status (which carries the revision for an owner only) is not asked.
  assert.equal(button(page.host, "Fetch again"), undefined);
  assert.equal(button(page.host, "Skip"), undefined);
  assert.equal(button(page.host, "Cut off"), undefined);
  assert.equal(button(page.host, "Remove external messages"), undefined);
  assert.deepEqual(page.asked, []);
  await page.end();
});

test("the banner part follows the open shared room and draws nothing elsewhere", async () => {
  const asked = [];
  Object.assign(globalThis, { document: fakeDocument([]), fetch: async (url, options) => {
    asked.push([url, options.method ?? "GET", options.body]);
    return answers()(url, options);
  } });
  const { createSlice } = await load("core/store.js");
  const { setMe } = await load("core/me.js");
  const { html, render } = await load("vendor/preact-htm.js");
  const { ExchangeStatusBanner } = await load("exchange/status.js");
  // The slices the page's own modules own; this test is the only reader and writer here.
  const sessions = createSlice("sessions", []);
  const activeId = createSlice("activeId", null);
  const rooms = createSlice("rooms", {});
  setMe(owner);
  const host = new FakeNode("div");
  render(html`<${ExchangeStatusBanner} />`, host);
  const chat = { id: "rivet", label: "Rivet", kind: "session" };
  const localRoom = { id: "pebble", label: "Pebble", kind: "room", form: "group", room_kind: "local" };
  const sharedRoom = { id: "scout", label: "Scout", kind: "room", form: "group", room_kind: "shared" };
  // One table: the chat that is open and the snapshot of the open room, as the skeleton test of task 25 reads them.
  const cases = [
    ["no chat", [], null, null, false],
    ["a session chat", [chat], "rivet", null, false],
    ["a local room", [localRoom], "pebble", null, false],
    ["a shared room without the exchange key", [sharedRoom], "scout", null, false],
    ["a shared room with the exchange key", [sharedRoom], "scout", { scout: { exchange: fixture.snapshot } }, true],
    ["the list says shared and the snapshot of the open room says local", [sharedRoom], "scout",
      { scout: { room: { kind: "local" }, exchange: fixture.snapshot } }, false],
  ];
  for (const [step, rows, chosen, snapshot, drawn] of cases) {
    sessions.update(() => rows);
    activeId.update(() => chosen);
    rooms.update(() => snapshot ?? {});
    await settle();
    assert.equal(host.firstChild !== null, drawn, step);
    if (drawn) assert.ok(host.textContent.includes("Link: current"), step);
  }
  await settle();
});