const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");
const fixture = require("./fixtures/room_snapshot.json");

const portrait = { width: 390, height: 844 };
const sideways = { width: 844, height: 390 };
const messages = Array.from({ length: 48 }, (_, index) => ({
  id: String(index + 1).padStart(32, "0"), seq: index + 1, kind: "message", role: "assistant",
  text: "This message wraps across several lines when the phone is upright. ".repeat(3) + index,
  timestamp: fixture.messages[0].timestamp + index,
  sender_id: fixture.members[0].id,
  mentions: [],
}));
const cases = [
  {
    name: "chat",
    entry: { id: "rivet", label: "Rivet", provider: "codex", kind: "session", send: true },
    snapshot: { status: "Ready", generation: "sample", send: true, events: messages, pending: [] },
    scroller: ".history",
  },
  {
    name: "room",
    entry: { ...fixture.room, kind: "room", room_kind: fixture.room.kind },
    snapshot: { ...fixture, earlier: null, messages, images: {} },
    scroller: ".feed",
  },
];

test("turning a phone keeps its draft, drawer, and place in the conversation", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    for (const { name, entry, snapshot, scroller } of cases) {
      const page = await browser.newPage({ viewport: portrait, isMobile: true, hasTouch: true });
      try {
        await page.addInitScript(() => {
          window.EventSource = class extends EventTarget {
            constructor() { super(); window.testStream = this; }
            close() {}
          };
        });
        await page.route("**/*", route => {
          const { pathname } = new URL(route.request().url());
          if (pathname === "/api/sessions") return route.fulfill({ json: { sessions: [entry] } });
          return serveApp(route, pathname);
        });
        await page.goto("http://localhost/#s=" + entry.id);
        await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
        await page.evaluate(value => window.testStream.dispatchEvent(
          new MessageEvent("snapshot", { data: JSON.stringify(value) })), snapshot);
        const history = page.locator(scroller);
        const rows = history.locator(".message");
        await rows.last().waitFor();
        const draft = page.locator(".composer:visible textarea");
        await draft.fill("A draft");
        await draft.blur();
        await history.evaluate(node => { node.scrollTop = 600; });
        const settle = () => page.evaluate(() => new Promise(done => {
          requestAnimationFrame(() => requestAnimationFrame(done));
        }));
        await settle();
        const firstVisible = await history.evaluate(node => {
          const top = node.getBoundingClientRect().top;
          return [...node.querySelectorAll(".message")].findIndex(row => row.getBoundingClientRect().bottom > top);
        });
        assert.ok(firstVisible >= 0, name);

        const location = page.url();
        await page.locator("#open-sessions").click();
        for (const viewport of [sideways, portrait]) {
          await page.setViewportSize(viewport);
          await settle();
          assert.equal(page.url(), location, name);
          assert.equal(await page.locator("#session-drawer").isVisible(), true, name);
          assert.equal(await draft.inputValue(), "A draft", name);
          if (name === "room") assert.equal(await page.locator(".room-side").isVisible(), false);
          const area = await history.boundingBox();
          const row = await rows.nth(firstVisible).boundingBox();
          assert.ok(row.y < area.y + area.height && row.y + row.height > area.y, name);
        }
      } finally {
        await page.close();
      }
    }
  } finally {
    await browser.close();
  }
});
