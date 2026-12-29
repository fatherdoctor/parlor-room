// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The pairing and the people of an exchange room (docs/designs/v05-exchange-room.md, section 7, task 27), drawn in the
// real page under its real security header. The test plays the routes from the contract fixture; no request leaves it.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp, web } = require("./web_source.js");

const origin = "http://localhost";
const contract = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/exchange_contract.json"), "utf8"));
const policy = /"Content-Security-Policy", "([^"]+)"/.exec(
  fs.readFileSync(path.join(__dirname, "../parlor_room/server.py"), "utf8"))[1];
const { room, pair, snapshot } = contract;
const REVISION = 3;
const DIGITS = "00001 00002 00003 00004 00005 00006";
const OTHER_DIGITS = "00001 00002 00003 00004 00005 00007";
const MARKUP = "<img src=x onerror=alert(1)>Kite";
const BOX = "I compared the digits with the other owner";

const outside = contract.rows.exchange_members;
const proposed = { ...outside, crossing_id: "5d2e9a41c07c", member_id: "out.5d2e9a41c07c", rev: 2, confirmed_rev: 1,
  handle: "draft", name: "Moss", state: "proposed" };
const local = { ...outside, site: "local", crossing_id: "3b7a0e94d1c5", member_id: "rivet", name: "Rivet",
  provider: "codex", model: "example-model" };
const operator = { ...outside, crossing_id: "81f3c6d07a2e", member_id: "out.81f3c6d07a2e", role: "operator", handle: null,
  name: "South desk", look: null, kind: null, provider: null, model: null };

const pendingOf = (kind, changes = {}) => ({ pair, epoch: kind === "rekey" ? 2 : 1, digits: DIGITS, partner_label: "South",
  partner_slug: "south", revision: REVISION, kind, distrust: false, ...changes });
const siteOf = ({ state = "confirmed", link = "current", pending = null, members = [], owner = true } = {}) => ({
  status: { exchange: { ...snapshot, state, link }, carrier: {},
    ...(owner && { revision: REVISION, pending_confirm: pending, repository: "both/record" }) },
  members: { pair, site_slug: "north", partner_slug: "south", takes: null,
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

test("a pairing and a key change show six groups with the partner, and Confirm waits for the box", async () => {
  for (const [kind, state] of [["pair", "accepted"], ["rekey", "confirmed"]]) {
    await withPeople(siteOf({ state, pending: pendingOf(kind) }), async ({ part, sends, button, says }) => {
      const pairing = part.locator("[data-pairing]");
      await pairing.waitFor();
      assert.deepEqual(await pairing.locator("[data-digits] code").allTextContents(), DIGITS.split(" "), kind);
      const words = await pairing.textContent();
      assert.ok(words.includes("South") && words.includes("south"), words);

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
    await part.locator("[data-digits]").filter({ hasText: "00007" }).waitFor();
    assert.equal(await part.getByLabel(BOX).isChecked(), false);
    assert.equal(await button("Confirm").isDisabled(), true);

    site.status.pending_confirm = pendingOf("pair", { digits: "00001 00002" });
    await reopen();
    await part.getByLabel(BOX).waitFor({ state: "detached" });
    assert.equal(await button("Confirm").count(), 0);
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

test("each member has its address, its state and the real agent, and a name is text", async () => {
  const hostile = { ...proposed, name: MARKUP };
  const clash = { ...proposed, crossing_id: "5d2e9a41c07d", handle: outside.handle, name: "Pebble" };
  await withPeople(siteOf({ members: [outside, hostile, clash, operator, local] }), async ({ part, row }) => {
    const cases = [
      [outside, ["Juniper", "claude · claude-sonnet-5-6 · live (their word)"], "@south/review · Confirmed"],
      [hostile, [MARKUP, "(their word)"], "@south/draft · Not confirmed"],
      [clash, ["Pebble"], "@south/review · Taken here"],
      [operator, ["South desk"], "Operator · Confirmed"],
      // Both sites may have the same short handle.
      [local, ["Rivet", "codex · example-model · live"], "@north/review · Confirmed"],
    ];
    for (const [member, parts, facts] of cases) {
      await row(member).waitFor();
      const words = await row(member).textContent();
      for (const part of parts) assert.ok(words.includes(part), `${part}: ${words}`);
      assert.equal(await row(member).locator(".account-facts").textContent(), facts);
    }
    assert.ok(!(await row(local).textContent()).includes("their word"), "this site knows its own agents");
    assert.equal(await part.locator("img").count(), 0);
    assert.equal(await part.evaluate(node => node.scrollWidth <= node.clientWidth), true, "nothing scrolls sideways");
  });
});

test("a decision names the revision of the proposal, and a refusal is words in its row", async () => {
  const cases = [
    ["Confirm", proposed, "confirm", "Confirmed"],
    ["Refuse", proposed, "refuse", "Refused"],
    ["Remove", outside, "remove", "Removed"],
    ["Confirm", proposed, "confirm", "Taken here", { status: 409, json: { error: "handle_taken" } }],
    ["Confirm", proposed, "confirm", "No free place", { status: 409, json: { error: "no_free_place" } }],
  ];
  for (const [press, member, decision, words, refused] of cases) {
    const site = siteOf({ members: [member] });
    await withPeople(site, async ({ sends, row }) => {
      await row(member).getByRole("button", { name: press, exact: true }).dblclick();
      await row(member).locator("[role=status]").filter({ hasText: words }).waitFor();
      assert.deepEqual(sends, [["handle",
        { room, crossing_id: member.crossing_id, rev: member.rev, decision, revision: REVISION }]], words);
      if (words === "Taken here") assert.match(await row(member).locator(".account-facts").textContent(), /Taken here/);
    }, () => {
      if (!refused) {
        const state = decision === "confirm" ? "confirmed" : "refused";
        site.members.outside = [{ ...member, state, confirmed_rev: state === "confirmed" ? member.rev : null }];
      }
      return refused;
    });
  }
});

test("the line about asks stands once for three agents, and each switch names it", async () => {
  const scout = { ...local, crossing_id: "3b7a0e94d1c6", member_id: "scout", handle: "scout", name: "Scout" };
  const pebble = { ...local, crossing_id: "3b7a0e94d1c7", member_id: "pebble", handle: "pebble", name: "Pebble" };
  await withPeople(siteOf({ members: [outside, local, scout, pebble] }), async ({ part, row }) => {
    await row(pebble).waitFor();
    const switches = part.getByRole("switch", { name: "South may ask this agent", exact: true });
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
