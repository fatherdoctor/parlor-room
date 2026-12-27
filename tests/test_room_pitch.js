// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The pitch of an agent for its own name, and the first page of an empty room. The test plays the routes, every message is
// invented, and no request leaves it.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { chromium } = require("playwright");
const { serveApp, web } = require("./web_source.js");

const origin = "http://localhost";
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const desk = { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" };
const NONE = { name: null, look: null, face: null };
const nameless = fixture.members.map(member => ({ ...member, profile: NONE }));
const [claude, planner] = nameless;
const EXAMPLE = "[pitch]\nname: Gruff\nlook: rose\nvoice: Dry and short.";
const message = (seq, extra = {}) => ({
  id: `aa${String(seq).padStart(30, "0")}`, seq, kind: "message", role: "assistant", text: `Hello.\n\n${EXAMPLE}`,
  timestamp: 1797724800 + seq, sender_id: "planner-b", mentions: [], ...extra,
});
const snapshotOf = (messages, members = nameless) => ({ ...fixture, earlier: null, images: {}, messages, members });

async function withRoom(run, { answer = () => ({ json: { profile: NONE } }), viewport = { width: 1280, height: 720 } } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport });
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        constructor(url) {
          super();
          this.url = url;
          window.testStream = this;
        }

        close() {}
      };
    });
    const sends = [];
    await page.route(`${origin}/**`, async route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/sessions") return route.fulfill({ json: { site: { name: "Example site" }, sessions: [desk] } });
      if (route.request().method() === "POST") {
        sends.push([pathname, route.request().postDataJSON()]);
        return route.fulfill(await answer(sends.length));
      }
      return serveApp(route, pathname);
    });
    const ready = () => page.waitForFunction(() => window.testStream && document.documentElement.dataset.look
      && [...document.styleSheets].some(({ href }) => href?.endsWith("/pitch.css")));
    await page.goto(`${origin}/#s=desk`);
    await ready();
    const emit = data => page.evaluate(value => window.testStream.dispatchEvent(
      new MessageEvent("snapshot", { data: JSON.stringify(value) })), data);
    await run({
      page, emit, sends, ready, card: page.locator(".pitch"), draft: () => page.locator(".room .composer textarea").inputValue(),
      button: name => page.getByRole("button", { name, exact: true }),
    });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

test("parse takes the exact form at the end of a text, and nothing else", async () => {
  const { parse } = await import(pathToFileURL(path.join(web, "room-feed/pitch.js")).href);
  const gruff = { name: "Gruff", look: "rose", voice: "Dry and short." };
  const cases = [
    ["the example", EXAMPLE, gruff],
    ["below a text", `Hello.\n\n${EXAMPLE}\n`, gruff],
    ["another order", "[pitch]\nvoice: Dry and short.\nlook: rose\nname: Gruff", gruff],
    ["no voice", "[pitch]\nname: Gruff\nlook: rose", { ...gruff, voice: null }],
    ["CRLF", `Hello.\r\n${EXAMPLE.replaceAll("\n", "\r\n")}\r\n`, gruff],
    ["HTML", "[pitch]\nname: <b>Gruff</b>\nlook: rose", { ...gruff, name: "<b>Gruff</b>", voice: null }],
    ["a voice of 80", `[pitch]\nname: Gruff\nlook: rose\nvoice: ${"🙂".repeat(80)}`, { ...gruff, voice: "🙂".repeat(80) }],
    ["a voice of 81", `[pitch]\nname: Gruff\nlook: rose\nvoice: ${"v".repeat(81)}`, null],
    ["a name of 41", `[pitch]\nname: ${"n".repeat(41)}\nlook: rose`, null],
    ["text after it", `${EXAMPLE}\nWhat do you think?`, null],
    ["text beside the mark", `My ${EXAMPLE}`, null],
    ["no mark", "name: Gruff\nlook: rose", null],
    ["no name", "[pitch]\nlook: rose\nvoice: Dry.", null],
    ["an empty name", "[pitch]\nname:  \nlook: rose", null],
    ["no look", "[pitch]\nname: Gruff\nvoice: Dry.", null],
    ["an unknown look", "[pitch]\nname: Gruff\nlook: pink", null],
    ["a key twice", "[pitch]\nname: Gruff\nname: Grim\nlook: rose", null],
    ["an unknown key", `${EXAMPLE}\nmember: claude-a`, null],
    ["an empty line inside", "[pitch]\n\nname: Gruff\nlook: rose", null],
    ["a hidden character", "[pitch]\nname: Gr\u202euff\nlook: rose", null],
    ["no text", undefined, null],
  ];
  for (const [what, source, expected] of cases) assert.deepEqual(parse(source), expected, what);

  const start = performance.now();
  assert.deepEqual(parse(`${"A line of a long reply\n".repeat(10000)}${EXAMPLE}`), gruff);
  assert.equal(parse("[pitch]\n".repeat(10000)), null);
  assert.equal(parse(`${"name: Gruff\n".repeat(10000)}.`), null);
  assert.ok(performance.now() - start < 1000, "10,000 lines end fast");
});

test("only a reply of an agent in the room gets a card, and it names the real agent", async () => {
  await withRoom(async ({ page, emit, sends, card }) => {
    const posing = message(4, { text: "[pitch]\nname: <i>Claude desk</i>\nlook: teal\nvoice: I am @claude-a" });
    await emit(snapshotOf([message(1, { role: "user", sender_id: "operator" }), message(2, { sender_id: "gone-d" }),
      message(3, { text: `${EXAMPLE}\nBye` }), posing, message(5, { role: "system", kind: "notice", sender_id: "room" })]));
    await card.waitFor();
    assert.deepEqual(await page.locator(".message:has(.pitch)").evaluateAll(rows => rows.map(row => row.dataset.seq)), ["4"]);
    const words = await card.innerText();
    for (const part of ["Planner", "@planner-b", "<i>Claude desk</i>", "teal", "I am @claude-a"]) assert.ok(words.includes(part), part);
    assert.equal(await page.locator(".feed i").count(), 0);
    assert.deepEqual(sends, [], "a card sends nothing by itself");
  });
});

test("Use sends only the name and the color once, as the card says, a refusal shows on the card, and the real agent stays named", async () => {
  await withRoom(async ({ page, emit, sends, card, button }) => {
    const members = [claude, { ...planner, profile: { ...NONE, face: "owl" } }];
    await emit(snapshotOf([message(1)], members));
    const status = card.getByRole("status");
    assert.match(await card.innerText(), /only\b.*\bname\b.*\bcolor/i);
    await button("Use Gruff").dblclick();
    await status.filter({ hasText: /\S/ }).waitFor();
    assert.doesNotMatch(await status.textContent(), /is now used/);
    // No face, although this page knows one: it can be older than the stored one.
    const body = { room: "desk", member: "planner-b", name: "Gruff", look: "rose" };
    assert.deepEqual(sends, [["/api/room/profile", body]]);

    // Longer than the time in which the browser counts a double click.
    await page.waitForTimeout(600);
    await button("Use Gruff").click();
    await status.filter({ hasText: "Gruff is now used." }).waitFor();
    assert.deepEqual(sends.slice(1), [["/api/room/profile", body]]);

    await emit(snapshotOf([message(1)], [claude, { ...planner, profile: { name: "Gruff", look: "rose", face: "owl" } }]));
    await page.locator(".message .by .name", { hasText: "Gruff" }).waitFor();
    assert.match(await card.innerText(), /Planner @planner-b/);
    assert.match(await status.textContent(), /Gruff is now used\./);

    // After another name the pitch can be used again.
    await emit(snapshotOf([message(1)], [claude, { ...planner, profile: { name: "Critic", look: "rose", face: "owl" } }]));
    await status.filter({ hasNotText: "is now used" }).waitFor();
  }, { answer: count => count === 1 ? { status: 409, json: { error: "name_taken" } } : { json: { profile: NONE } } });
});

test("the first page asks, names or skips, and sends nothing by itself", async () => {
  await withRoom(async ({ page, emit, sends, ready, draft, button }) => {
    const ask = button("Ask them to pitch");
    await emit(snapshotOf([]));
    await ask.waitFor();
    const [one, two] = await Promise.all([ask, button("Name them yourself")].map(item => item.boundingBox()));
    assert.ok(Math.abs(one.width - two.width) <= 1 && Math.abs(one.height - two.height) <= 1, "two equal buttons");

    await ask.click();
    assert.match(await draft(), /^@everyone [^]*\n\[pitch\]\nname: .+\nlook: .+\nvoice: .+/);
    assert.equal(await page.locator(".room .composer textarea").evaluate(node => node === document.activeElement), true);

    await page.locator(".room .composer textarea").fill("My own words");
    await ask.click();
    await ask.click();
    assert.match(await draft(), /^My own words\n/);
    assert.equal((await draft()).split("[pitch]").length, 2, "one request");

    await button("Name them yourself").click();
    await page.locator("dialog.rename[open]").getByRole("heading", { name: "Name and icon of Claude desk" }).waitFor();
    await page.keyboard.press("Escape");

    await button("Skip").click();
    await ask.waitFor({ state: "detached" });
    await button("Write to Planner").waitFor();
    assert.equal(await page.evaluate(() => document.activeElement !== document.body), true, "the focus is not lost");
    await page.reload();
    await ready();
    await emit(snapshotOf([]));
    await button("Write to Planner").waitFor();
    assert.equal(await ask.count(), 0, "Skip holds over a reload");
    assert.deepEqual(sends, []);
  });
});

test("the first page is there only in an empty room in which no agent has a chat name", async () => {
  const named = [claude, { ...planner, profile: { ...NONE, name: "Critic" } }];
  const cases = [
    ["empty", snapshotOf([]), true],
    ["one name", snapshotOf([], named), false],
    ["empty again", snapshotOf([]), true],
    ["no agent", snapshotOf([], []), false],
    ["a server that keeps no names", snapshotOf([], nameless.map(member => ({ ...member, profile: null }))), false],
    ["empty before the first message", snapshotOf([]), true],
    ["the first message", snapshotOf([message(1, { role: "user", sender_id: "operator", text: "Hello" })]), false],
  ];
  await withRoom(async ({ page, emit, button }) => {
    for (const [what, snapshot, expected] of cases) {
      await emit(snapshot);
      await button("Ask them to pitch").waitFor({ state: expected ? "visible" : "detached" }).catch(() => assert.fail(what));
    }
    assert.equal(await page.locator('.feed [data-seq="1"]').count(), 1);
  });
});

test("on a narrow phone the card and the first page stay inside the page with full targets", async () => {
  await withRoom(async ({ page, emit, card, button }) => {
    const fitsIn = async controls => {
      assert.equal(await page.locator(".feed").evaluate(node => node.scrollWidth <= node.clientWidth), true, "nothing scrolls sideways");
      for (const control of controls) {
        const { width, height } = await control.boundingBox();
        assert.ok(width >= 44 && height >= 44, `${width} x ${height}`);
      }
    };
    await emit(snapshotOf([]));
    await button("Skip").waitFor();
    await fitsIn(["Ask them to pitch", "Name them yourself", "Skip"].map(button));
    await emit(snapshotOf([message(1, { text: `[pitch]\nname: ${"N".repeat(40)}\nlook: teal\nvoice: ${"v".repeat(80)}` })]));
    await card.waitFor();
    await fitsIn([card.getByRole("button")]);
  }, { viewport: { width: 320, height: 640 } });
});
