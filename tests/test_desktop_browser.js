// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// A one-on-one chat and a room on a wide screen. All names and messages are invented.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const sessions = [{ id: "demo", label: "Demo chat", provider: "claude", kind: "session", send: true },
  { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" }];
const at = 1797724800;
const long = "A long answer for a wide page, with many words in it. ".repeat(8).trim();
const step = { kind: "tool", role: "system", text: "date", summary: "Bash", call_id: "one" };
const chat = { status: "Connected", send: true, generation: "demo", pending: [], events: [
  { id: "ask", kind: "message", role: "user", text: "Which tide comes next?", timestamp: at },
  { ...step, id: "one", timestamp: at + 2 }, { ...step, id: "one-result", tool_result: true, timestamp: at + 3 },
  { id: "reply", kind: "message", role: "assistant", text: long, timestamp: at + 9, duration_seconds: 9 }] };
const room = { ...fixture, earlier: null, images: {}, messages: ["operator", "claude-a"].map((sender, index) => ({
  id: `aa${String(index).padStart(30, "0")}`, seq: index + 1, kind: "message", role: index ? "assistant" : "user", text: index ? long : "Which tide comes next?",
  timestamp: at + index, sender_id: sender, mentions: [] })) };

async function withPage(run, { id = "demo", width = 1440, touch = false } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width, height: 900 }, hasTouch: touch, isMobile: touch, locale: "en-US" });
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
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/sessions") return route.fulfill({ json: { sessions } });
      if (pathname === "/api/room/summary") {
        return route.fulfill({ json: { room_generation: fixture.room_generation, last_seq: 0, member_count: 2, paused: false, muted: false } });
      }
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/#s=${id}`);
    await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
    await page.evaluate(value => window.testStream.dispatchEvent(new MessageEvent("snapshot", { data: JSON.stringify(value) })), id === "desk" ? room : chat);
    await page.locator(".message").nth(1).waitFor();
    await run(page);
  } finally {
    await browser.close();
  }
}

test("the time of a line of steps is as small as the time of a bubble, and only the pointer or the keyboard shows it", async () => {
  await withPage(async page => {
    const summary = page.locator(".activity > summary"), time = summary.locator("time");
    assert.equal(await time.isVisible(), false);
    await summary.hover();
    assert.equal(await time.isVisible(), true);
    const [own, words, stamp] = await Promise.all([time, summary.locator(".activity-time"), page.locator(".stamp").first()].map(item =>
      item.evaluate(node => ({ size: getComputedStyle(node).fontSize, color: getComputedStyle(node).color, x: node.getBoundingClientRect().x }))));
    assert.deepEqual([own.size, own.color], [stamp.size, words.color]);
    assert.ok(own.x > words.x, "behind the line, not before it");
    await page.mouse.move(0, 0);
    assert.equal(await time.isVisible(), false);
    await summary.focus();
    await page.keyboard.press("Enter");
    assert.equal(await time.isVisible(), true);
  });
});
