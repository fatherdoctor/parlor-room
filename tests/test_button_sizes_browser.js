// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The size of every button on a phone: the finger gets at least 44 px, the eye less. The bar of the page is low.
// All names and messages are invented.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const sessions = [{ id: "demo", label: "Demo chat", provider: "claude", kind: "session", send: true, approvals: true },
  { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" }];
const chat = { status: "Ready", send: true, generation: "demo", pending: [],
  events: [{ id: "one", kind: "message", role: "assistant", text: "A line and a block:\n```\nls\n```" }] };
const said = (seq, text) => ({ id: `aa${String(seq).padStart(30, "0")}`, seq, kind: "message", role: "assistant", text,
  timestamp: 1797724800 + seq, sender_id: "claude-a", mentions: [] });
const room = { ...fixture, earlier: 1, images: {}, offers: ["nudge", "mute", "remove", "add"],
  messages: [said(1, "A line\n".repeat(30)), said(2, "[pitch]\nname: Gruff\nlook: rose\nvoice: Dry and short.")] };

async function open(browser, width, id, snapshot) {
  const page = await browser.newPage({ viewport: { width, height: 800 }, isMobile: true, hasTouch: true });
  await page.addInitScript(() => {
    window.EventSource = class extends EventTarget {
      constructor() {
        super();
        window.testStream = this;
      }

      close() {}
    };
  });
  await page.route(`${origin}/**`, route => {
    const file = new URL(route.request().url()).pathname;
    if (file === "/api/sessions") {
      const extra = Array.from({ length: 24 }, (_, index) => ({ ...sessions[0], id: `extra-${index}`, label: `Chat ${index}` }));
      return route.fulfill({ json: { sessions: [...sessions, ...extra], site: { name: "Example site" } } });
    }
    if (file === "/api/room/summary") {
      return route.fulfill({ json: { room_generation: fixture.room_generation, last_seq: 0, member_count: 2, paused: false, muted: false } });
    }
    return serveApp(route, file);
  });
  await page.goto(`${origin}/#s=${id}`);
  await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
  await page.evaluate(data => window.testStream.dispatchEvent(
    new MessageEvent("snapshot", { data: JSON.stringify(data) })), snapshot);
  return page;
}

// Every button in sight, with the place that a finger can hit and the part that has a ground or a frame.
const buttonsOf = page => page.evaluate(() => [...document.querySelectorAll("button")]
  .filter(node => node.checkVisibility({ visibilityProperty: true })).map(node => {
    const { width, height } = node.getBoundingClientRect();
    const style = getComputedStyle(node);
    const clear = color => color === "rgba(0, 0, 0, 0)";
    // The button of a member's row, the line about the kind of a room and its three dots reach further than their own box.
    const after = getComputedStyle(node, "::after");
    const [wide, high] = after.position === "absolute" && after.content !== "none" ? [after.width, after.height].map(parseFloat) : [0, 0];
    const edge = style.backgroundClip === "padding-box" ? parseFloat(style.borderTopWidth) : 0;
    const drawn = !clear(style.borderTopColor) && parseFloat(style.borderTopWidth) ? height : clear(style.backgroundColor) ? 0 : height - 2 * edge;
    return { name: (node.getAttribute("aria-label") ?? node.textContent).trim().slice(0, 40), width: Math.max(width, wide), height: Math.max(height, high),
      drawn, row: node.matches(".session-button, [role=menuitem]"), face: node.matches(".face-row button") };
  }));

async function check(page, view, names) {
  const buttons = await buttonsOf(page);
  for (const name of names) assert.ok(buttons.some(button => button.name.startsWith(name)), `${view} has ${name}: ${buttons.map(button => button.name)}`);
  for (const button of buttons) {
    // The faces in the head stand close, so that four of them fit beside the title.
    assert.ok(button.width >= (button.face ? 40 : 44) && button.height >= 44, `${view}, ${button.name}: a finger has ${button.width} x ${button.height} px`);
    if (!button.row) assert.ok(button.drawn <= 36.5, `${view}, ${button.name}: the eye sees ${button.drawn} px`);
  }
}

for (const width of [360, 412]) {
  test(`at ${width} px each button has 44 px for the finger and at most 36 px for the eye, and the bar is low`, async () => {
    const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    try {
      let page = await open(browser, width, "demo", chat);
      await page.locator(".message").waitFor();
      const bar = await page.locator(".topbar").evaluate(node => node.offsetHeight);
      assert.ok(bar >= 48 && bar <= 56, `the bar of a chat has ${bar} px`);
      await check(page, "a chat", ["Chats", "More", "Send"]);
      assert.equal(await page.getByRole("button", { name: "Voice" }).count(), 0);
      await page.locator("#message").fill("A message");
      await page.locator(".message .copy").first().click();
      await check(page, "a chat with a text", ["Copy", "Send"]);
      await page.locator("#open-sessions").click();
      await check(page, "the drawer", ["Close", "Demo chat", "Desk", "Settings"]);
      const gear = page.locator("#session-drawer #rail-settings");
      const bounds = await gear.boundingBox();
      const last = page.locator("#mobile-session-list [data-session]").last();
      await last.scrollIntoViewIfNeeded();
      assert.deepEqual(await gear.boundingBox(), bounds);
      const row = await last.boundingBox();
      assert.ok(row.y + row.height <= bounds.y);
      await gear.click();
      await check(page, "Settings", ["Text size", "Theme", "Done"]);
      for (const [id, name] of [["theme", "Theme"], ["text-size", "Text size"]]) {
        const button = page.locator(`#settings-dialog #open-${id}`);
        await button.click();
        await check(page, name, ["Done"]);
        await page.locator(`#${id}-dialog`).getByRole("button", { name: "Done" }).click();
        assert.ok(await button.evaluate(node => node === document.activeElement));
      }
      await page.locator("#settings-dialog .settings-close button").click();
      assert.ok(await gear.evaluate(node => node === document.activeElement));
      await page.locator("#session-drawer").getByRole("button", { name: "Close" }).click();
      await page.locator("#open-menu").click();
      await check(page, "the menu", ["Connection details"]);
      await page.close();

      page = await open(browser, width, "desk", room);
      await page.locator(".pitch").waitFor();
      const head = await page.locator(".room-head").evaluate(node => node.offsetHeight);
      assert.ok(head >= 48 && head <= 56, `the head of a room has ${head} px`);
      await check(page, "a room", ["Chats", "More", "Planner", "Mention", "Add an image", "Send", "Use Gruff"]);
      await page.locator("#open-menu").click();
      await page.getByRole("menuitem", { name: "Members" }).click();
      await check(page, "the members", ["Close"]);
      await page.locator(".room-dialog .member[data-color] button.name").last().click();
      await check(page, "the menu of a member", ["Unmute", "Remove from room"]);
      await page.getByRole("menuitem", { name: "Remove from room" }).click();
      await check(page, "the question", ["Cancel", "Remove"]);
    } finally {
      await browser.close();
    }
  });
}
