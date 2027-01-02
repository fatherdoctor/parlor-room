// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The pairing and the people of an exchange room (docs/designs/v05-exchange-room.md), drawn in the
// real page under its real security header. The test plays the routes from the contract fixture; no request leaves it.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { chromium } = require("playwright");
const { serveApp, web } = require("./web_source.js");

const origin = "http://localhost";
const contract = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/exchange_contract.json"), "utf8"));
const policy = /"Content-Security-Policy", "([^"]+)"/.exec(
  fs.readFileSync(path.join(__dirname, "../parlor_room/server.py"), "utf8"))[1];
const { room, pair, snapshot } = contract;
const REVISION = 3;
const DIGITS = "004 821";
const OTHER_DIGITS = "004 822";
const MARKUP = "<img src=x onerror=alert(1)>Kite";
const BOX = "We both see this number";

const outside = contract.rows.exchange_members;
const proposed = { ...outside, crossing_id: "5d2e9a41c07c", member_id: "out.5d2e9a41c07c", rev: 2, confirmed_rev: 1,
  handle: "draft", name: "Moss", state: "proposed" };
const local = { ...outside, site: "local", crossing_id: "3b7a0e94d1c5", member_id: "rivet", name: "Rivet",
  provider: "codex", model: "example-model" };
const operator = { ...outside, crossing_id: "81f3c6d07a2e", member_id: "out.81f3c6d07a2e", role: "operator", handle: "kite",
  name: "Kite", look: null, kind: null, provider: null, model: null };

const pendingOf = (kind, changes = {}) => ({ pair, epoch: kind === "rekey" ? 2 : 1, digits: DIGITS, partner_label: "South",
  partner_slug: "south", revision: REVISION, kind, distrust: false, ...changes });
const siteOf = ({ state = "confirmed", link = "current", pending = null, members = [], owner = true } = {}) => ({
  status: { exchange: { ...snapshot, state, link }, carrier: {},
    ...(owner && { revision: REVISION, pending_confirm: pending, repository: "both/record" }) },
  members: { pair, takes: null,
    local: members.filter(row => row.site === "local"), outside: members.filter(row => row.site === "outside") },
});

// `answer(name, body, site)` plays a write: it may change `site` and give an answer; without one the answer is good.
async function withPeople(site, run, answer = () => undefined) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width: 360, height: 740 } });
    const problems = [];
    const sends = [];
    page.on("pageerror", error => problems.push(error.message));
    page.on("request", sent => { if (!sent.url().startsWith(`${origin}/`)) problems.push(sent.url()); });
    await page.addInitScript(() => {
      window.cspViolations = [];
      document.addEventListener("securitypolicyviolation", event => window.cspViolations.push(event.violatedDirective));
      window.EventSource = class extends EventTarget { close() {} };
    });
    await page.route(`${origin}/**`, async route => {
      const url = new URL(route.request().url());
      if (url.pathname === "/") {
        return route.fulfill({ path: path.join(web, "index.html"), contentType: "text/html",
          headers: { "Content-Security-Policy": policy } });
      }
      if (url.pathname === "/api/sessions") return route.fulfill({ json: { site: { name: "Example site" }, sessions: [] } });
      const name = /^\/api\/exchange\/(\w+)$/.exec(url.pathname)?.[1];
      if (name && route.request().method() === "GET") {
        assert.equal(url.searchParams.get("room"), room);
        const given = site[name];
        return route.fulfill(given.refused ? { status: given.refused, json: { error: given.error } } : { json: given });
      }
      if (name) {
        const body = route.request().postDataJSON();
        sends.push([name, body]);
        return route.fulfill(await answer(name, body, site) ?? { json: {} });
      }
      if (url.pathname.startsWith("/api/")) return route.fulfill({ status: 404, json: { error: "none" } });
      return serveApp(route, url.pathname);
    });
    await page.goto(`${origin}/`);
    await page.locator("#settings-dialog").waitFor({ state: "attached" });
    // The part stands in a dialog of its own, as it does in Settings, and asks for the state when that opens.
    await page.evaluate(async id => {
      const { ExchangePeople } = await import("/exchange/people.js");
      const { html, render } = await import("/vendor/preact-htm.js");
      const dialog = Object.assign(document.createElement("dialog"), { id: "people-test" });
      document.body.append(dialog);
      render(html`<${ExchangePeople} room=${id} />`, dialog);
      dialog.showModal();
    }, room);
    const part = page.locator("#people-test");
    await run({
      page, part, sends,
      button: name => part.getByRole("button", { name, exact: true }),
      row: member => part.locator(`[data-member="${member.crossing_id}"]`),
      says: words => part.locator("[role=status]").filter({ hasText: words }).first().waitFor(),
      reopen: () => part.evaluate(node => { node.close(); node.showModal(); }),
    });
    assert.deepEqual(await page.evaluate(() => window.cspViolations), []);
    assert.deepEqual(problems, []);
  } finally {
    await browser.close();
  }
}

test("the list after @ offers the members of both sites and knows the site of an outside one", async () => {
  const part = name => import(pathToFileURL(path.join(web, `room-feed/${name}.js`)).href);
  const { choicesFor, mentionAt } = await part("mention-picker");
  const { externalOrigin } = await part("external");
  const member = (id, handle, site, extra = {}) => ({ id, handle, label: handle, site, state: "active", ...extra });
  const agents = [member("rivet", "rivet", "local"), member("out.3b7a0e94d1c5", "juniper", "outside")];
  const persons = [member("out.81f3c6d07a2e", "kite", "outside", { role: "operator" })];
  const members = [...agents, ...persons];
  const offered = state => choicesFor(mentionAt("@", 1),
    { room: { form: "group" }, members: agents, persons, exchange: { ...snapshot, state } });
  assert.deepEqual(offered("confirmed").map(row => row.handle), ["rivet", "juniper", "kite", "everyone"]);
  assert.deepEqual(offered("cut").map(row => row.handle), ["rivet", "everyone"]);
  // This label is what draws the globe at a row.
  assert.deepEqual(members.map(one => externalOrigin({}, snapshot, one)?.label ?? null),
    [null, snapshot.partner.label, snapshot.partner.label]);
});

test("a pairing and a key change show two groups with the partner, and Confirm waits for the box", async () => {
  for (const [kind, state] of [["pair", "accepted"], ["rekey", "confirmed"]]) {
    await withPeople(siteOf({ state, pending: pendingOf(kind) }), async ({ part, sends, button, says }) => {
      const pairing = part.locator("[data-pairing]");
      await pairing.waitFor();
      assert.deepEqual(await pairing.locator("[data-digits] code").allTextContents(), DIGITS.split(" "), kind);
      const words = await pairing.textContent();
      assert.ok(words.includes("South") && !words.includes("south"), words);

      assert.equal(await button("Confirm").isDisabled(), true, kind);
      await part.getByLabel(BOX).check();
      assert.equal(await button("Confirm").isDisabled(), false, kind);
      await part.getByLabel(BOX).uncheck();
      assert.equal(await button("Confirm").isDisabled(), true, kind);
      await part.getByLabel(BOX).check();
      await button("Confirm").dblclick();
      await says(/Confirmed/);
      // The digits are compared by people: the request names the pair and the revision alone.
      assert.deepEqual(sends, [["confirm", { room, pair, revision: REVISION }]], kind);
      assert.equal(await button("Confirm").count(), 0, "a confirmation that was given is not asked for again");
    });
  }
});

test("new digits need a new comparison, and digits that cannot be read cannot be confirmed", async () => {
  const site = siteOf({ state: "accepted", pending: pendingOf("pair") });
  await withPeople(site, async ({ part, button, says, reopen }) => {
    await part.getByLabel(BOX).check();
    await button("Confirm").click();
    await says("Changed meanwhile");
    await part.locator("[data-digits]").filter({ hasText: OTHER_DIGITS }).waitFor();
    assert.equal(await part.getByLabel(BOX).isChecked(), false);
    assert.equal(await button("Confirm").isDisabled(), true);

    const sixGroups = Array(6).fill("00001").join(" ");
    for (const digits of [sixGroups, "00001 00002", "004822", "004 82", "004 822 1", "004 82x", "", [OTHER_DIGITS]]) {
      // A good number stands before each bad one, so the box that goes is the one of this case.
      site.status.pending_confirm = pendingOf("pair", { digits: OTHER_DIGITS });
      await reopen();
      await part.getByLabel(BOX).waitFor();
      site.status.pending_confirm = pendingOf("pair", { digits });
      await reopen();
      await part.getByLabel(BOX).waitFor({ state: "detached" });
      assert.equal(await button("Confirm").count(), 0, JSON.stringify(digits));
    }
  }, () => {
    site.status.pending_confirm = pendingOf("pair", { digits: OTHER_DIGITS, revision: REVISION + 1 });
    return { status: 409, json: { error: "stale_revision" } };
  });
});

test("the window goes from the repository to the end of the link, with no text about a sign-in or a key", async () => {
  const quiet = words => assert.doesNotMatch(words, /sign-in|deploy key|SSH|Warning:/i);
  await withPeople(siteOf({ state: "invited", link: "pending" }), async ({ part }) => {
    await part.getByText("Waiting for the other site.").waitFor();
    quiet(await part.textContent());
  });
  const everything = siteOf({ link: "slow", pending: pendingOf("rekey"), members: [outside, local] });
  await withPeople(everything, async ({ part }) => {
    await part.getByText("This link", { exact: true }).waitFor();
    const words = (await part.textContent()).trim();
    quiet(words);
    assert.ok(words.startsWith("Repository: both/record"), words);
    const places = ["The link to South is slow.", "Confirm the key change", "Members of South", "Members of this site",
      "This link", "Remove their messages from this room", "Cut off South"].map(text => words.indexOf(text));
    assert.ok(places.every((place, index) => place > (places[index - 1] ?? 0)), places.join());
  });
  // A link that works needs no sentence.
  await withPeople(siteOf({ members: [local] }), async ({ part, row }) => {
    await row(local).waitFor();
    assert.doesNotMatch(await part.textContent(), /The link to|No answer from/);
  });
});

test("a room without a pairing says the next step, a failed read offers another try, and an invitation waits", async () => {
  const refused = { refused: 503, error: "exchange_unavailable" };
  // The answer of exchange/api.py before the first invitation: every field of the snapshot, with no partner.
  const unpaired = (owner = true) => ({
    status: {
      exchange: { pair: null, state: "unpaired", site_slug: "north", partner: null, link: null, link_reason: null,
        rewrite_supported: null, last_in: null, last_out: null, held: null, external: {}, outbound: {},
        not_taken_here: {}, removed: [] },
      carrier: { fetch: null, push: null, rewrite_supported: null, habit_broken: false },
      ...(owner && { revision: null, pending_confirm: null, repository: "both/record" }),
    },
    members: { pair: null, local: [], outside: [], takes: null, roster_refusal: null },
  });
  const step = /parlor-room exchange invite/;
  const failure = /Could not load the exchange of this room/;
  const waiting = /Waiting for the other site/;
  for (const [what, site, said, buttons, repository] of [
    ["no pairing", unpaired(), step, [], 1],
    ["no pairing, for a viewer", unpaired(false), step, [], 0],
    ["a failed read", { status: refused, members: refused }, failure, ["Try again"], 0],
    ["a pairing that waits", siteOf({ state: "invited", link: "pending" }), waiting, null, 1]]) {
    await withPeople(site, async ({ part, button }) => {
      await part.locator("p").filter({ hasText: said }).waitFor();
      const words = await part.textContent();
      for (const other of [step, failure, waiting]) assert.equal(other.test(words), other === said, `${what}: ${other}`);
      if (buttons) assert.deepEqual(await part.locator("button").allTextContents(), buttons, what);
      else assert.equal(await button("Try again").count(), 0, what);
      assert.equal(await part.getByText("Repository: both/record").count(), repository, what);
    });
  }
});

test("the cut asks first, goes once at a double press, says its refusal, and leaves the removal alone", async () => {
  const site = siteOf();
  let refused = { status: 409, json: { error: "stale_revision" } };
  await withPeople(site, async ({ part, sends, button, says }) => {
    // The second press of a double click answers no question.
    await button("Cut off South").dblclick();
    await button("Cut off").waitFor();
    assert.deepEqual(sends, []);
    await button("Cut off").dblclick();
    await says("Changed meanwhile");
    assert.deepEqual(sends, [["cut", { room, revision: REVISION }]]);

    refused = undefined;
    await button("Cut off South").click();
    await button("Cut off").click();
    await says("The link to South is cut off.");
    assert.equal(sends.length, 2);
    assert.deepEqual(await part.locator("button").allTextContents(), ["Remove their messages from this room"]);
  }, () => {
    if (!refused) {
      site.status = { ...site.status, revision: REVISION + 1,
        exchange: { ...site.status.exchange, state: "cut", link: "cut" } };
    }
    return refused ?? { json: { state: "cut" } };
  });
});

test("partner rows show member roles and blocked members have a reason", async () => {
  const hostile = { ...proposed, name: MARKUP, no_free_place: true };
  const clash = { ...proposed, crossing_id: "5d2e9a41c07d", handle: outside.handle, name: "Pebble", taken_here: true };
  await withPeople(siteOf({ members: [outside, hostile, clash, operator, local] }), async ({ part, row, sends }) => {
    for (const [member, role, reason] of [[outside, /^@review · Agent$/, null], [hostile, /Agent/, /No free place/],
      [clash, /Agent/, /Taken here/], [operator, /^@kite · Person$/, null]]) {
      await row(member).waitFor();
      const facts = await row(member).locator(".account-facts").textContent();
      assert.match(facts, role);
      assert.doesNotMatch(facts, /claude/);
      assert.ok((await row(member).textContent()).includes(member.name));
      assert.equal(await row(member).getByRole("button").count(), 0);
      if (reason) assert.match(await row(member).textContent(), reason);
      else assert.doesNotMatch(await row(member).textContent(), /Taken here|No free place/);
    }
    const localFacts = await row(local).locator(".account-facts").textContent();
    assert.match(localFacts, /@review · Agent/);
    assert.doesNotMatch(localFacts, /north/);
    assert.doesNotMatch(await row(local).textContent(), /codex|example-model/);
    assert.deepEqual(sends, []);
    assert.equal(await part.locator("img").count(), 0);
    assert.equal(await part.evaluate(node => node.scrollWidth <= node.clientWidth), true);
  });
});

test("the members list shows a refusal until the list can be sent", async () => {
  const site = siteOf({ members: [local] });
  site.members.roster_refusal = "secret";
  await withPeople(site, async ({ part, row, reopen }) => {
    await row(local).waitFor();
    const notice = part.getByRole("status").filter({ hasText: /list of members/i });
    for (const [reason, words] of [["secret", /password|key/i], ["secret_files", /check/i],
      ["access", /check/i], ["no_free_place", /free place/i]]) {
      site.members.roster_refusal = reason;
      await reopen();
      await notice.filter({ hasText: words }).waitFor();
    }
    site.members.roster_refusal = null;
    await reopen();
    await notice.waitFor({ state: "detached" });
    await row(local).waitFor();
  });
});

test("the line about asks stands once for three agents, and each switch names it", async () => {
  const scout = { ...local, crossing_id: "3b7a0e94d1c6", member_id: "scout", handle: "scout", name: "Scout" };
  const pebble = { ...local, crossing_id: "3b7a0e94d1c7", member_id: "pebble", handle: "pebble", name: "Pebble" };
  await withPeople(siteOf({ members: [outside, local, scout, pebble] }), async ({ part, row }) => {
    await row(pebble).waitFor();
    const switches = part.getByRole("switch", { name: /Everyone of .* may ask/ });
    assert.equal(await switches.count(), 3);
    assert.equal(await part.getByText("works on your account").count(), 1);
    assert.doesNotMatch(await part.textContent(), /Warning:/);
    for (const box of await switches.all()) {
      assert.match(await box.evaluate(node => document.getElementById(node.getAttribute("aria-describedby")).textContent),
        /works on your account, within your limits/);
    }
  });
});

test("the asks switch is only at an agent of this site, says what it means, and goes back when refused", async () => {
  const site = siteOf({ members: [outside, operator, local] });
  let refused;
  await withPeople(site, async ({ part, sends, row, says }) => {
    const box = row(local).getByRole("switch");
    await box.waitFor();
    assert.equal(await part.getByRole("switch").count(), 1);
    assert.equal(await box.isChecked(), false);
    const meaning = await box.evaluate(node => document.getElementById(node.getAttribute("aria-describedby")).textContent);
    assert.match(meaning, /works on your account/);

    await box.click();
    await says("Asks are on");
    assert.equal(await box.isChecked(), true);
    refused = { status: 503, json: { error: "exchange_unavailable" } };
    await box.click();
    await says("Could not save");
    assert.equal(await box.isChecked(), true, "the switch shows what the server holds");
    assert.deepEqual(sends, [true, false].map(on => ["asks", { room, member_id: "rivet", on, revision: REVISION }]));
  }, (name, { on }) => {
    if (!refused) site.members.local = [{ ...local, asks: on }];
    return refused;
  });
});

test("nobody but an owner of a pairing that is not cut gets a control, and a failure is said", async () => {
  const members = [outside, proposed, local];
  // After a cut an owner can still remove what came from the other site, and nothing else.
  for (const [what, site, controls] of [["a viewer", siteOf({ members, owner: false }), []],
    ["a cut", siteOf({ members, state: "cut", link: "cut" }), ["Remove their messages from this room"]]]) {
    await withPeople(site, async ({ part, row }) => {
      await row(local).waitFor();
      assert.deepEqual(await part.locator("button, input").allTextContents(), controls, what);
      assert.equal(await part.getByText("Repository:").count(), controls.length, what);
    });
  }
  const site = { ...siteOf({ state: "accepted", pending: pendingOf("pair") }), members: { refused: 503, error: "exchange_unavailable" } };
  await withPeople(site, async ({ part, button, reopen }) => {
    await part.locator("[data-digits]").waitFor();
    site.status = { refused: 503, error: "exchange_unavailable" };
    await reopen();
    await part.getByText("Could not load the exchange").waitFor();
    site.status = siteOf({ state: "accepted", pending: pendingOf("pair") }).status;
    await button("Try again").click();
    await part.locator("[data-digits]").waitFor();
  });
});
