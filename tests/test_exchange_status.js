// The link status, the limits, the habit stop and the cut of the exchange room in the page
// (docs/designs/v05-exchange-room.md). The shared names come from parlor_room/exchange/records.py
// and parlor_room/exchange/retention.py; the data is the contract fixture that tests/exchange_fakes.py reads. Every site,
// name and text is invented, every request stays inside the test, and no test connects to a remote host.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { execFileSync } = require("node:child_process");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { fakeDocument, settle } = require("./test_device_prefs.js");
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
// `snapshot` may be a function, for a pairing that changes under the open window. A person who is no owner gets no
// revision, and the rosters are empty: tests/test_exchange_people.js has the members.
function answers({ snapshot = fixture.snapshot, revision = 3, cut = { state: "cut" }, removed = 2, hold = {},
  fail = null, isOwner = true } = {}) {
  return async (url, options) => {
    const [route] = url.split("?");
    if (route === "/api/exchange/status") {
      const exchange = typeof snapshot === "function" ? snapshot() : snapshot;
      return response(200, { exchange, carrier: {}, ...(isOwner && { revision, pending_confirm: null }) });
    }
    if (route === "/api/exchange/members") return response(200, { local: [], outside: [] });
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

// The Exchange window of one tab, and a fetch that answers from `answer` and keeps every request. `draw` shows another
// room in the same window.
async function openWindow(answer) {
  const doc = fakeDocument([["div", "window"]]);
  const asked = [];
  Object.assign(globalThis, { document: doc, fetch: async (url, options) => {
    asked.push([url, options.method ?? "GET", options.body]);
    return answer(url, options);
  } });
  const { html, render } = await load("vendor/preact-htm.js");
  const { ExchangePeople } = await load("exchange/people.js");
  const host = doc.getElementById("window");
  const draw = room => render(html`<${ExchangePeople} room=${room} />`, host);
  draw(ROOM);
  await settle();
  return { host, asked, draw, end: async () => { render(null, host); await settle(); } };
}

const REMOVE = "Remove their messages from this room";
const CUT_LINE = `The link to ${PARTNER_LABEL} is cut off.`;
// The button that opens the question names the other site; the one that answers it says "Cut off" alone.
const opener = (label = PARTNER_LABEL) => `Cut off ${label}`;
async function press(host, label) {
  const found = button(host, label);
  assert.ok(found, label);
  found.fire("click");
  await settle();
}

// One tab with the bar drawn for `person`, and a fetch that answers from `answer` and keeps every request.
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
// The lines the bar or the window states as text of their own: a <p> with no element inside, so a button label never
// counts as a line.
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
  // all — it draws the link, the hold and the cut — and names neither the table nor the meta key.
  // The guard turns red if a later edit gives the page a member read of its own instead of the API.
  const source = fs.readFileSync(path.join(web, "exchange/status.js"), "utf8");
  assert.doesNotMatch(source, /exchange_members|room_meta/);
});

test("every link word and every link_reason has its line", async () => {
  const { linkLine, reasonNotice } = await load("exchange/status.js");
  // One table: each word of records.LINK_WORDS and its sentence. A link that works has none.
  const lines = {
    current: null, slow: "The link to South is slow.", away: "No answer from South now.",
    held: "A message from South is held.", stopped: "The link to South is stopped.", cut: CUT_LINE,
    pending: "The link to South is not confirmed yet.",
  };
  assert.deepEqual(shared.link_words, Object.keys(lines), "the table holds every link word");
  for (const word of shared.link_words) assert.equal(linkLine(word, PARTNER_LABEL), lines[word], word);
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

test("the bar is not there while the link works, and says every fault without the cut or the removal", async () => {
  const { linkLine, reasonNotice, heldNotice } = await load("exchange/status.js");
  const held = { origin: fixture.snapshot.partner.site, epoch: 1, n: 98, why: "bad_mac" };
  // One table: what the snapshot says, and the sentences of the bar.
  const cases = [
    ["a link that works", {}, []],
    ...shared.link_words.filter(word => word !== "current")
      .map(word => [word, { link: word }, [linkLine(word, PARTNER_LABEL)]]),
    ...shared.link_reasons.map(reason => [reason, { link_reason: reason }, [reasonNotice(reason, PARTNER_LABEL)]]),
    ["a held message", { link: "held", held }, [linkLine("held", PARTNER_LABEL), heldNotice(held, PARTNER_LABEL)]],
  ];
  for (const [step, change, sentences] of cases) {
    const snapshot = { ...fixture.snapshot, ...change };
    const page = await start(owner, answers({ snapshot }), snapshot);
    if (!sentences.length) {
      assert.equal(page.host.firstChild, null, step);
      assert.deepEqual(page.asked, [], `${step}: nothing is asked`);
    }
    for (const sentence of sentences) assert.ok(page.host.textContent.includes(sentence), `${step}: ${sentence}`);
    const labels = page.host.all(node => node.localName === "button").map(node => node.textContent);
    assert.deepEqual(labels.filter(label => /^(Cut off|Remove)/.test(label)), [], step);
    // The fault ends, and the bar goes with it.
    page.draw(fixture.snapshot);
    await settle();
    assert.equal(page.host.firstChild, null, `${step}: the bar goes`);
    await page.end();
  }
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
  assert.ok(page.host.textContent.includes("The link to South is stopped."));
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
  // The step that frees the link, which tests/test_exchange_blocked_push.py proves. A viewer reads it too.
  assert.match(other.host.textContent, /Remove that message/);
  await other.end();
  const seen = await start(viewer, answers({ snapshot: blocked }), blocked);
  assert.match(seen.host.textContent, /Remove that message/);
  await seen.end();
});

test("the bar of a room without a pairing names the command that starts it, and asks and offers nothing", async () => {
  const unpaired = { ...fixture.snapshot, pair: null, state: "unpaired", partner: null, link: null, link_reason: null,
    held: null, external: {}, outbound: {} };
  for (const person of [viewer, owner]) {
    const page = await start(person, answers({ snapshot: unpaired }), unpaired);
    assert.match(page.host.textContent, /parlor-room exchange invite/, person.role);
    assert.deepEqual(page.host.all(node => node.localName === "button"), [], person.role);
    assert.deepEqual(page.asked, [], person.role);
    // The pairing is there: the line goes.
    page.draw(fixture.snapshot);
    await settle();
    assert.equal(page.host.firstChild, null, person.role);
    await page.end();
  }
});

test("the cut asks once, says that the link is cut off, and keeps the removal after it", async () => {
  const page = await openWindow(answers());
  // The first press asks once: the question, and no request.
  await press(page.host, opener());
  assert.ok(page.host.textContent.includes(`Cut off ${PARTNER_LABEL}? Nothing is sent about it, and the room stays here.`));
  assert.deepEqual(posts(page.asked, "/api/exchange/cut"), []);
  // Cancel puts the question away.
  await press(page.host, "Cancel");
  assert.equal(page.host.textContent.includes(`Cut off ${PARTNER_LABEL}?`), false);
  // The second ask confirms: one write, and a double press sends one request.
  await press(page.host, opener());
  const confirm = button(page.host, "Cut off");
  assert.ok(confirm);
  confirm.fire("click");
  confirm.fire("click");
  await settle();
  assert.deepEqual(bodies(page.asked, "/api/exchange/cut"), [{ room: ROOM, revision: 3 }]);
  // The answer shows the cut (F11, F28) as a line of its own, and the question and its buttons are gone.
  assert.ok(plainLines(page.host).includes(CUT_LINE));
  // The removal alone stays after the cut (C4.4) and works (5.4), with the revision the cut raised.
  assert.deepEqual(page.host.all(node => node.localName === "button").map(node => node.textContent), [REMOVE]);
  await press(page.host, REMOVE);
  assert.deepEqual(bodies(page.asked, "/api/exchange/purge-external"), [{ room: ROOM, revision: 4 }]);
  assert.ok(page.host.textContent.includes("Removed from the room here: 2 messages. Nothing was sent to South."));
  await page.end();
});

test("a new pairing after a cut ends the local word of the cut (3.11)", async () => {
  let snapshot = fixture.snapshot;
  const page = await openWindow(answers({ snapshot: () => snapshot }));
  await press(page.host, opener());
  await press(page.host, "Cut off");
  assert.ok(plainLines(page.host).includes(CUT_LINE));
  // The two owners pair again: a new pair ID, and the state that the window reads next is not cut. The local line
  // ends, and the cut is offered again.
  snapshot = { ...fixture.snapshot, link: "pending", pair: "1111222233334444" };
  await press(page.host, REMOVE);
  assert.ok(plainLines(page.host).includes("The link to South is not confirmed yet."));
  assert.equal(plainLines(page.host).includes(CUT_LINE), false);
  assert.ok(button(page.host, opener()));
  await page.end();
});

test("the bar reads the revision again for a new pairing", async () => {
  const stopped = { ...fixture.snapshot, link: "stopped", link_reason: "habit_broken" };
  const page = await start(owner, answers({ snapshot: stopped }), stopped);
  const reads = () => page.asked.filter(([url]) => url.startsWith("/api/exchange/status")).length;
  const before = reads();
  page.draw({ ...stopped, pair: "1111222233334444" });
  await settle();
  assert.equal(reads(), before + 1);
  await page.end();
});

test("a failed first read is offered again, and the repair works once the revision came", async () => {
  const stopped = { ...fixture.snapshot, link: "stopped", link_reason: "habit_broken" };
  const held = { ...fixture.snapshot, link: "held",
    held: { origin: fixture.snapshot.partner.site, epoch: 1, n: 98, why: "bad_mac" } };
  const refused = async () => response(503, { error: "exchange_unavailable" });
  const offline = async () => { throw new TypeError("The connection was lost"); };
  const again = page => press(page.host, "Try again");
  const pairAgain = page => page.draw({ ...stopped, pair: "1111222233334444" });
  // One table: the fault, its repair button, how the first reads fail, and what brings the next read.
  const cases = [
    ["a refused read of a stop", stopped, "Clear the stop", refused, again],
    ["a lost connection under a held message", held, "Fetch again", offline, again],
    ["a new pairing after a refused read", stopped, "Clear the stop", refused, pairAgain],
  ];
  for (const [step, snapshot, repair, fail, recover] of cases) {
    const answer = answers({ snapshot });
    let readStatus = fail;
    const page = await start(owner, (url, options) =>
      (url.startsWith("/api/exchange/status") ? readStatus : answer)(url, options), snapshot);
    const reads = () => page.asked.filter(([url]) => url.startsWith("/api/exchange/status")).length;
    // A further snapshot of the same fault reads nothing, so the offer must stand there; it stays after a second failure.
    page.draw({ ...snapshot });
    await settle();
    assert.equal(reads(), 1, step);
    await again(page);
    assert.equal(reads(), 2, step);
    assert.ok(button(page.host, "Try again"), step);
    assert.ok(shut(button(page.host, repair)), step);
    // The next read succeeds late: until then no write goes out.
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    readStatus = async (url, options) => { await gate; return answer(url, options); };
    await recover(page);
    await settle();
    assert.equal(reads(), 3, step);
    await press(page.host, repair);
    assert.deepEqual(posts(page.asked, "/api/exchange/hold"), [], step);
    release();
    await settle();
    assert.equal(button(page.host, "Try again"), undefined, step);
    assert.ok(!shut(button(page.host, repair)), step);
    await press(page.host, repair);
    assert.deepEqual(bodies(page.asked, "/api/exchange/hold").map(({ revision }) => revision), [3], step);
    await page.end();
  }
});

test("the cut and the removal stay within reach when the new state cannot be read after a write", async () => {
  let lost = false;
  const answer = answers();
  const page = await openWindow(async (url, options) => {
    if (lost && url.startsWith("/api/exchange/status")) return response(503, { error: "exchange_unavailable" });
    return answer(url, options);
  });
  await press(page.host, opener());
  lost = true;
  await press(page.host, "Cut off");
  assert.ok(plainLines(page.host).includes(CUT_LINE), "the cut was made, and the window says so");
  assert.equal(button(page.host, opener()), undefined);
  assert.ok(button(page.host, REMOVE));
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
  // The drawn window says the same: after a cut, the removal keeps its words.
  const page = await openWindow(answers());
  await press(page.host, opener());
  await press(page.host, "Cut off");
  await press(page.host, REMOVE);
  assert.ok(page.host.textContent.includes("Removed from the room here: 2 messages. Nothing was sent to South."));
  assert.doesNotMatch(page.host.textContent, /erased/i);
  await page.end();
});

test("a refused removal keeps its button and says the refusal", async () => {
  const page = await openWindow(answers({ fail: "/api/exchange/purge-external" }));
  const purge = button(page.host, REMOVE);
  await press(page.host, REMOVE);
  assert.equal(button(page.host, REMOVE), purge, "the button stays");
  assert.ok(page.host.textContent.includes("Nothing was changed: the exchange is unavailable. Try again later."));
  await page.end();
});

test("a refused cut says the refusal and is offered again", async () => {
  const page = await openWindow(answers({ fail: "/api/exchange/cut" }));
  await press(page.host, opener());
  await press(page.host, "Cut off");
  assert.ok(page.host.textContent.includes("Nothing was changed: the exchange is unavailable. Try again later."));
  assert.equal(page.host.textContent.includes(CUT_LINE), false);
  assert.ok(button(page.host, opener()));
  await page.end();
});

test("a write stays shut until the revision arrives, and goes once it has", async () => {
  // The revision of the key file comes with GET /api/exchange/status, owner only; api.py refuses a write that
  // does not carry the current revision as stale (409). Until the revision arrives every write button is shut
  // (disabled) and `write` itself refuses, so a press cannot send {revision: null}. FakeNode fires a disabled
  // button like any other (test_device_prefs.js, `fire`), so the guard is what the press meets.
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  const stopped = { ...fixture.snapshot, link: "stopped", link_reason: "habit_broken" };
  const answer = answers({ snapshot: stopped });
  const late = async (url, options) => {
    if (url.startsWith("/api/exchange/status")) await gate;
    return answer(url, options);
  };
  const page = await start(owner, late, stopped);   // the status request is still out: the revision is still missing
  assert.ok(shut(button(page.host, "Clear the stop")), "the button is shut while the revision is missing");
  assert.equal(button(page.host, "Try again"), undefined, "a read that is still out has not failed");
  await press(page.host, "Clear the stop");
  assert.deepEqual(posts(page.asked, "/api/exchange/hold"), [], "the press of a shut button sends nothing");
  release();
  await settle();
  await press(page.host, "Clear the stop");
  assert.deepEqual(bodies(page.asked, "/api/exchange/hold").map(({ revision }) => revision), [3]);
  assert.ok(!shut(button(page.host, "Clear the stop")), "the button opens when the revision arrives");
  await page.end();

  // The window holds the removal and the cut back in the same way: neither stands there before the revision came, and
  // both are shut while a write and the read after it are out.
  let open;
  const reading = new Promise(resolve => { open = resolve; });
  let arrived;
  const writing = new Promise(resolve => { arrived = resolve; });
  const plain = answers();
  const shown = await openWindow(async (url, options) => {
    if (url.startsWith("/api/exchange/status")) await reading;
    if (url === "/api/exchange/purge-external") await writing;
    return plain(url, options);
  });
  assert.equal(button(shown.host, REMOVE), undefined);
  assert.equal(button(shown.host, opener()), undefined);
  open();
  await settle();
  await press(shown.host, REMOVE);
  for (const label of [REMOVE, opener()]) assert.ok(shut(button(shown.host, label)), label);
  await press(shown.host, REMOVE);
  arrived();
  await settle();
  assert.deepEqual(bodies(shown.asked, "/api/exchange/purge-external"), [{ room: ROOM, revision: 3 }]);
  for (const label of [REMOVE, opener()]) assert.ok(!shut(button(shown.host, label)), label);
  await shown.end();
});

// The answers for several rooms: each has a partner of its own.
function answerRooms() {
  const labels = { "second-room": "North desk", "third-room": "Kite" };
  let room = ROOM;
  const answer = answers({ snapshot: () => ({ ...fixture.snapshot,
    partner: { ...fixture.snapshot.partner, label: labels[room] ?? PARTNER_LABEL } }) });
  return (url, options) => {
    if (url.startsWith("/api/exchange/status")) room = new URLSearchParams(url.split("?")[1]).get("room");
    return answer(url, options);
  };
}

test("a room switch takes the question, the cut and a note away", async () => {
  // The window can go from one shared room to another. Every local word of one room is no word of another: the question
  // of the cut, the line of the cut, and a removal note.
  const page = await openWindow(answerRooms());
  await press(page.host, opener());
  assert.ok(page.host.textContent.includes("Cut off South? Nothing is sent about it"));
  page.draw("second-room");
  await settle();
  assert.equal(page.host.textContent.includes("Cut off South?"), false, "the question is the old room's");
  await press(page.host, opener("North desk"));
  await press(page.host, "Cut off");
  assert.ok(plainLines(page.host).includes("The link to North desk is cut off."));
  page.draw("third-room");
  await settle();
  assert.equal(page.host.textContent.includes("is cut off."), false, "the cut is the old room's");
  assert.ok(button(page.host, opener("Kite")), "the new room offers its own cut");
  await press(page.host, REMOVE);
  assert.ok(page.host.textContent.includes("Removed from the room here: 2 messages"));
  page.draw("fourth-room");
  await settle();
  assert.equal(page.host.textContent.includes("Removed from the room here"), false, "the note is the old room's");
  await page.end();
});

test("a late answer of one room is no word of another", async () => {
  // A write that is still out when the room changes belongs to the old room, so its answer and its error land in no
  // room (the pattern of hosts/host-list.js, "a late answer cannot reveal hosts after the owner changes"). Without it
  // the late cut would stand in the new, uncut room, and the late removal would put a note of the old room there.
  let releaseCut;
  const cutGate = new Promise(resolve => { releaseCut = resolve; });
  let releasePurge;
  const purgeGate = new Promise(resolve => { releasePurge = resolve; });
  const read = answerRooms();
  const { host, asked, draw, end } = await openWindow(async (url, options) => {
    if (url === "/api/exchange/cut") { await cutGate; return response(200, { state: "cut" }); }
    if (url === "/api/exchange/purge-external") { await purgeGate; return response(200, { removed: 2 }); }
    return read(url, options);
  });
  // The cut of the first room is confirmed, and its answer is still out.
  await press(host, opener());
  await press(host, "Cut off");
  assert.equal(posts(asked, "/api/exchange/cut").length, 1);
  // The room changes before the answer lands: the new room draws no word of the old room's cut.
  draw("second-room");
  await settle();
  releaseCut();
  await settle();
  assert.equal(host.textContent.includes("is cut off."), false, "the late cut is the old room's");
  assert.ok(button(host, opener("North desk")), "the new room offers its own cut");
  // The same for a removal note of the second room, landing after a further switch.
  await press(host, REMOVE);
  assert.equal(posts(asked, "/api/exchange/purge-external").length, 1);
  draw("third-room");
  await settle();
  // The removal that is still out for the second room holds back no cut of the third.
  await press(host, opener("Kite"));
  await press(host, "Cut off");
  assert.equal(bodies(asked, "/api/exchange/cut").at(-1).room, "third-room");
  releasePurge();
  await settle();
  assert.equal(host.textContent.includes("Removed from the room here"), false, "the late note is the old room's");
  await end();
});

test("a late answer of the bar is no word of another room", async () => {
  const stopped = { ...fixture.snapshot, link: "stopped", link_reason: "habit_broken" };
  let refuse;
  const gate = new Promise(resolve => { refuse = resolve; });
  const answer = answers({ snapshot: stopped });
  const page = await start(owner, async (url, options) => {
    if (url === "/api/exchange/hold" && JSON.parse(options.body).room === ROOM) {
      await gate;
      return response(503, { error: "exchange_unavailable" });
    }
    return answer(url, options);
  }, stopped);
  await press(page.host, "Clear the stop");
  page.draw(stopped, "second-room");
  await settle();
  // The write that is still out for the first room holds back none of the second, and its refusal lands nowhere.
  await press(page.host, "Clear the stop");
  assert.deepEqual(bodies(page.asked, "/api/exchange/hold").map(({ room }) => room), [ROOM, "second-room"]);
  refuse();
  await settle();
  assert.equal(page.host.textContent.includes("Nothing was changed"), false);
  await page.end();
});

test("the revision of one room is no revision of another, and no late answer revives it", async () => {
  // api.py refuses a write with a stale revision (409). The revision belongs to one room's key file: a room
  // switch takes it away until the new room's own GET answers, and a late answer of the old room — its GET was
  // still out across the switch — revives no revision. The bar stays mounted across the switch, so it shows this.
  const stopped = { ...fixture.snapshot, link: "stopped", link_reason: "habit_broken" };
  const clear = "Clear the stop";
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
      return response(200, { exchange: stopped, revision: room === ROOM ? 3 : 7,
        pending_confirm: null, carrier: {} });
    }
    if (route === "/api/exchange/hold") return response(200, {});
    return response(404, { error: "not_found" });
  } });
  const { setMe } = await load("core/me.js");
  const { html, render } = await load("vendor/preact-htm.js");
  const { ExchangeStatus } = await load("exchange/status.js");
  setMe(owner);
  const host = doc.getElementById("status");
  const second = { ...stopped, partner: { ...stopped.partner, label: "North desk" } };
  const draw = (room, own) => render(html`<${ExchangeStatus} roomId=${room} exchange=${own} owner=${true} />`, host);
  const sent = () => bodies(asked, "/api/exchange/hold").map(({ room, revision }) => ({ room, revision }));
  draw(ROOM, stopped);
  await settle();
  gates[0].release();            // the first room answers revision 3
  await settle();
  // The switch takes the revision away: until the new room answers, no write can go with the old number.
  draw("second-room", second);
  await settle();
  await press(host, clear);
  assert.deepEqual(sent(), [], "the old room's revision is no revision here");
  gates[1].release();            // the new room answers revision 7
  await settle();
  await press(host, clear);
  assert.deepEqual(sent(), [{ room: "second-room", revision: 7 }]);
  gates[2].release();            // the read that follows the write
  await settle();
  // A late answer of the first room revives no revision of the new one.
  draw(ROOM, stopped);           // gates[3]: the first room's GET, still out
  await settle();
  draw("second-room", second);   // gates[4]: back to the new room
  await settle();
  gates[4].release();            // the new room answers revision 7 again
  await settle();
  gates[3].release();            // the old room's answer lands late
  await settle();
  await press(host, clear);
  assert.equal(sent().length, 2);
  assert.deepEqual(sent().at(-1), { room: "second-room", revision: 7 });
});

test("a viewer reads the link and the notices but presses nothing", async () => {
  const snapshot = { ...fixture.snapshot, link: "held",
    held: { origin: fixture.snapshot.partner.site, epoch: 1, n: 98, why: "bad_mac" } };
  const page = await start(viewer, answers({ snapshot }), snapshot);
  assert.ok(page.host.textContent.includes("A message from South is held."));
  assert.ok(page.host.textContent.includes("Held: a message from South failed its check"));
  // The owner's controls are absent, and the status (which carries the revision for an owner only) is not asked.
  assert.equal(button(page.host, "Fetch again"), undefined);
  assert.equal(button(page.host, "Skip"), undefined);
  assert.deepEqual(page.asked, []);
  await page.end();
  // The window says the same sentence and offers neither the cut nor the removal.
  const shown = await openWindow(answers({ snapshot, isOwner: false }));
  assert.ok(plainLines(shown.host).includes("A message from South is held."));
  assert.equal(shown.host.textContent.includes("This link"), false);
  assert.deepEqual(shown.host.all(node => node.localName === "button"), []);
  await shown.end();
});
