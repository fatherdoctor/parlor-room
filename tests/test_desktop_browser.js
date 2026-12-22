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
// Longer than the screen, so that the conversation scrolls.
const long = "A long answer for a wide page, with many words in it. ".repeat(8).trim();
const answer = Array(12).fill(long).join("\n\n");
const step = { kind: "tool", role: "system", text: "date", summary: "Bash", call_id: "one" };
const chat = { status: "Connected", send: true, generation: "demo", pending: [], events: [
  { id: "ask", kind: "message", role: "user", text: "Which tide comes next?", timestamp: at },
  { ...step, id: "one", timestamp: at + 2 }, { ...step, id: "one-result", tool_result: true, timestamp: at + 3 },
  { id: "reply", kind: "message", role: "assistant", text: answer, timestamp: at + 9, duration_seconds: 9 }] };
const room = { ...fixture, earlier: null, images: {}, messages: ["operator", "claude-a"].map((sender, index) => ({
  id: `aa${String(index).padStart(30, "0")}`, seq: index + 1, kind: "message", role: index ? "assistant" : "user", text: index ? answer : "Which tide comes next?",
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
    const [own, words, stamp] = await Promise.all([time, summary.locator(".activity-time"), page.locator(".stamp").nth(1)].map(item =>
      item.evaluate(node => ({ size: getComputedStyle(node).fontSize, color: getComputedStyle(node).color, x: node.getBoundingClientRect().x }))));
    assert.deepEqual([own.size, own.color], [stamp.size, stamp.color]);
    assert.ok(own.x > words.x, "behind the line, not before it");
    await page.mouse.move(0, 0);
    assert.equal(await time.isVisible(), false);
    await summary.focus();
    await page.keyboard.press("Enter");
    assert.equal(await time.isVisible(), true);
  });
});

const edges = (page, selector) => page.locator(selector).evaluateAll(nodes => nodes.map(node => {
  const { left, right } = node.getBoundingClientRect();
  return [left, right].map(Math.round);
}));
const opacity = locator => locator.evaluate(node => getComputedStyle(node).opacity);

for (const width of [500, 900, 1024, 1440, 1920]) {
  test(`at ${width} px the bubbles of a chat and of a room end where the message box ends, and a line stays readable`, async () => {
    for (const id of ["demo", "desk"]) {
      await withPage(async page => {
        const [box] = await edges(page, id === "demo" ? "#composer" : ".room > .composer");
        for (const bubble of await edges(page, ".message > .body")) assert.deepEqual(bubble, box, id);
        const [[left, right]] = await edges(page, ".message[data-role=agent] .copy > p");
        assert.ok(right - left <= 672, `${id}: ${right - left} px`);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      }, { id, width });
    }
  });
}

test("in a room each face stands in its bubble, beside the name and not over it", async () => {
  await withPage(async page => {
    for (const row of await page.locator(".message").all()) {
      const [face, body, name, copy] = await Promise.all([".face", ".body", ".name", ".copy"].map(part => row.locator(part).first().boundingBox()));
      assert.ok(face.x > body.x && face.x + face.width < body.x + body.width && face.y > body.y && face.y + face.height <= copy.y + 1);
      assert.ok(face.x + face.width <= name.x || face.x >= name.x + name.width);
    }
  }, { id: "desk" });
});

test("Copy and Play come with the pointer and with the focus", async () => {
  await withPage(async page => {
    const reply = page.locator(".message").nth(1), actions = reply.locator(".message-actions");
    assert.equal(await opacity(actions), "0");
    // The answer is longer than the screen, so its first line comes into view.
    await reply.locator(".copy > p").first().hover();
    assert.equal(await opacity(actions), "1");
    const [bar, line] = await Promise.all([actions, reply.locator(".copy")].map(part => part.boundingBox()));
    assert.ok(bar.y + bar.height <= line.y + 6, `the text stays free: ${bar.y + bar.height - line.y}`);
    await page.mouse.move(0, 0);
    assert.equal(await opacity(actions), "0");
    await page.locator(".activity > summary").focus();
    await page.keyboard.press("Tab");
    assert.equal(await reply.locator(".message-copy").evaluate(node => node === document.activeElement), true);
    assert.equal(await opacity(actions), "1");
  });
});

test("a tablet of the same width has no pointer, so Copy and Play always stand beside the bubble", async () => {
  await withPage(async page => {
    const reply = page.locator(".message").nth(1), actions = reply.locator(".message-actions");
    assert.equal(await opacity(actions), "1");
    const [[, end]] = await edges(page, ".message[data-role=agent] > .body");
    const [[start]] = await edges(page, ".message[data-role=agent] > .message-actions");
    assert.ok(start >= end);
    // A finger reaches it: nothing lies over it.
    await actions.locator(".message-copy").tap({ trial: true });
  }, { width: 1024, touch: true });
});
