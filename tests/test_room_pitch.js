// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The pitch of an agent for its own name in a room, and an empty room, which asks for no names. The test plays the routes,
// every message is invented, and no request leaves it. tests/test_first_name.js has the question in the chat of an agent.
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
    await page.goto(`${origin}/#s=desk`);
    await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look
      && [...document.styleSheets].some(({ href }) => href?.endsWith("/pitch.css")));
    const emit = data => page.evaluate(value => window.testStream.dispatchEvent(
      new MessageEvent("snapshot", { data: JSON.stringify(value) })), data);
    await run({
      page, emit, sends, card: page.locator(".pitch"), draft: () => page.locator(".room .composer textarea").inputValue(),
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

test("Use sends the sender of the message once, a refusal shows on the card, and the real agent stays named", async () => {
  await withRoom(async ({ page, emit, sends, card, button }) => {
    const members = [claude, { ...planner, profile: { ...NONE, face: "owl" } }];
    await emit(snapshotOf([message(1)], members));
    const status = card.getByRole("status");
    await button("Use Gruff").dblclick();
    await status.filter({ hasText: /\S/ }).waitFor();
    assert.doesNotMatch(await status.textContent(), /is now used/);
    const body = { room: "desk", member: "planner-b", name: "Gruff", look: "rose", face: "owl" };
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

test("an empty room shows its faces and the message box, and asks for no names", async () => {
  const named = [claude, { ...planner, profile: { ...NONE, name: "Critic" } }];
  for (const width of [1280, 360]) {
    await withRoom(async ({ page, emit, sends, draft, button }) => {
      for (const members of [nameless, named]) {
        await emit(snapshotOf([], members));
        const empty = page.locator(".feed .empty-room");
        await empty.getByRole("button", { name: members === named ? "Write to Critic" : "Write to Planner" }).waitFor();
        assert.equal(await empty.locator(".face").count(), 2);
        assert.equal(await page.locator(".room .composer textarea").isVisible(), true);
        for (const name of ["Ask for a pitch", "Name it yourself", "Skip"]) assert.equal(await button(name).count(), 0, name);
        assert.equal(await page.locator(".feed h2").count(), 0, "no heading that asks");
      }
      assert.deepEqual([await draft(), sends], ["", []]);
    }, { viewport: { width, height: 720 } });
  }
});

test("on a narrow phone the card and the empty room stay inside the page with full targets", async () => {
  await withRoom(async ({ page, emit, card, button }) => {
    const fitsIn = async controls => {
      assert.equal(await page.locator(".feed").evaluate(node => node.scrollWidth <= node.clientWidth), true, "nothing scrolls sideways");
      for (const control of controls) {
        const { width, height } = await control.boundingBox();
        assert.ok(width >= 44 && height >= 44, `${width} x ${height}`);
      }
    };
    await emit(snapshotOf([]));
    await button("Write to Planner").waitFor();
    await fitsIn(["Write to Claude desk", "Write to Planner"].map(button));
    await emit(snapshotOf([message(1, { text: `[pitch]\nname: ${"N".repeat(40)}\nlook: teal\nvoice: ${"v".repeat(80)}` })]));
    await card.waitFor();
    await fitsIn([card.getByRole("button")]);
  }, { viewport: { width: 320, height: 640 } });
});
