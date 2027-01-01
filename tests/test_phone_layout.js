const assert = require("node:assert/strict");
const { test } = require("node:test");
const vm = require("node:vm");
const { declarations, moduleScript, serveApp } = require("./web_source.js");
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

test("an open settings list closes when its chat switches to the phone layout", () => {
  const shell = moduleScript("shell/phone.js");
  const list = moduleScript("menu/setting-list.js");
  const setup = [
    shell, declarations(["place", "List"], list), 'List({ ui: { fields: { model: {} } }, field: "model" });',
  ].join("\n");
  const phoneQuery = vm.runInNewContext(shell + "\nPHONE");

  for (const [width, height, touch, closes, change = "resize"] of [
    [390, 844, true, true], [844, 390, true, true],
    [844, 390, false, false], [844, 700, true, false],
    [844, 390, true, true, "change"],
  ]) {
    const window = new EventTarget();
    const media = Object.assign(new EventTarget(), { matches: false });
    const dialog = { open: false, showModal() { this.open = true; }, querySelector() {} };
    let viewportWidth = change === "resize" ? 1024 : width;
    const matchMedia = query => query === phoneQuery ? media : { matches: viewportWidth <= 704 };
    vm.runInNewContext(setup, {
      window, matchMedia, useRef: () => ({ current: dialog }),
      useLayoutEffect: (effect, deps) => { if (deps) effect(); },
      settingNote: () => ({}), html() {}, LABELS: {},
      closeSettingList: () => { dialog.open = false; },
      element: () => ({ querySelector() {} }),
    });

    assert.equal(dialog.open, true);
    viewportWidth = width;
    media.matches = width <= 704 || (touch && height <= 480 && width <= 960);
    (change === "resize" ? window : media).dispatchEvent(new Event(change));
    assert.equal(dialog.open, !closes, `${width}x${height} ${touch ? "touch" : "mouse"} ${change}`);
  }
});

test("a phone held sideways keeps the facts, the ring and the message times of a phone", async () => {
  const entry = { id: "rivet", label: "Rivet", provider: "codex", kind: "session", send: true };
  const snapshot = {
    status: "Ready", generation: "sample", send: true, pictures: true, pending: [],
    context: { model: "example-model", effort: "high", branch: "a-long-branch-name-".repeat(6) },
    // The last line is short, so a phone has room for the time in it.
    events: [{ ...messages[0], text: "A first paragraph that is much wider than the last one.\n\nDone" }],
  };
  const families = { codex: {
    read_at: Math.floor(Date.now() / 1000), meters: [{ label: "All models", window: "week", used: 42, resets_at: null }],
  } };
  const { chromium } = require("playwright");
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    for (const [width, height, touch, phone] of [
      [844, 390, true, true], [667, 375, true, true], [844, 390, false, false], [1280, 800, false, false],
    ]) {
      const name = `${width}x${height} ${touch ? "touch" : "mouse"}`;
      const page = await browser.newPage({ viewport: { width, height }, isMobile: touch, hasTouch: touch });
      try {
        await page.addInitScript(() => {
          window.EventSource = class extends EventTarget {
            constructor() { super(); window.testStream = this; }
            close() {}
          };
        });
        await page.route("**/*", route => {
          const { pathname } = new URL(route.request().url());
          if (pathname === "/api/sessions") {
            return route.fulfill({ json: { site: { name: "Example site" }, sessions: [entry] } });
          }
          if (pathname === "/api/usage") return route.fulfill({ json: { families } });
          return serveApp(route, pathname);
        });
        await page.goto("http://localhost/#s=" + entry.id);
        await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
        await page.evaluate(value => window.testStream.dispatchEvent(
          new MessageEvent("snapshot", { data: JSON.stringify(value) })), snapshot);

        await page.locator(`${phone ? ".topbar" : ".rail-foot"} .usage-ring`).waitFor();
        await page.waitForFunction(() => document.querySelector(".message .stamp")?.dataset.place === "line");
        assert.equal(await page.locator(".message .stamp").isVisible(), phone, `${name}: the time`);
        const bar = page.locator(".phone-context button");
        assert.equal(await bar.isVisible(), phone, `${name}: the bar`);
        assert.equal(await page.locator("#composer-context").isVisible(), !phone, `${name}: the row of facts`);
        if (!phone) continue;

        const plus = page.locator(".add-picture");
        await plus.waitFor();
        for (const text of ["", "A long draft ".repeat(20)]) {
          await page.locator("#message").fill(text);
          const [field, add, own, send, form] = await Promise.all(
            [page.locator("#message"), plus, bar, page.locator("#send"), page.locator("#composer")]
              .map(item => item.boundingBox()));
          const places = `${name}: ${JSON.stringify([field, add, own, send, form])}`;
          assert.ok(field.x + field.width <= add.x && add.x + add.width <= own.x && own.x + own.width <= send.x, places);
          assert.ok(own.y >= form.y && own.y + own.height <= form.y + form.height && Math.abs(own.y - send.y) <= 1, places);
          assert.ok(own.width >= 44 && own.height >= 44, places);
        }
        await bar.tap();
        assert.equal(await page.locator("#details-dialog").isVisible(), true, `${name}: a tap opens the details`);
      } finally {
        await page.close();
      }
    }
  } finally {
    await browser.close();
  }
});

test("turning a phone keeps its draft, drawer, and place in the conversation", async () => {
  const { chromium } = require("playwright");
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
