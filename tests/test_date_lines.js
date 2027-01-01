// Date lines between the days of a room feed and of the chat of one agent: table checks of the room in a fixed time zone
// (including DST transitions), and browser checks at 390x844 and 1280 wide with Playwright and Chromium (CHROMIUM_PATH
// names a system browser). The table checks of the chat are in test_date_lines_chat.js. All names and messages are
// invented, and no request leaves this file.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
// The table tests draw the real modules against a stand-in DOM; they need no browser and no python3, so the web folder
// is worked out here. The browser helpers take serveApp from web_source.js only when a browser is present.
const web = path.join(__dirname, "..", "parlor_room", "web");

let chromium;
try {
  ({ chromium } = require("playwright"));
} catch {
  // The table test needs no browser; browser checks skip when Playwright is absent.
}
const browserTest = (name, fn) => test(name, chromium ? {} : { skip: "Playwright is not installed" }, fn);

const origin = "http://localhost";
const ZONE = "America/Chicago";
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const desk = { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" };
const members = [
  { ...fixture.members[0], id: "rivet", handle: "rivet", handles: ["rivet"], label: "Rivet",
    profile: { name: "Rivet", look: "teal", face: null } },
  { ...fixture.members[1], id: "moss", handle: "moss", handles: ["moss"], label: "Moss",
    profile: { name: "Moss", look: "amber", face: null } },
];
const load = name => import(pathToFileURL(path.join(web, "room-feed", name)).href);
const utc = (year, month, day, hour = 0, minute = 0, second = 0) => Math.floor(Date.UTC(year, month - 1, day, hour, minute, second) / 1000);
const msg = (seq, timestamp, extra = {}) => ({
  id: `dd${String(seq).padStart(30, "0")}`, seq, kind: "message", role: "assistant",
  text: `Message ${seq}\nwith\nfive\nshort\nlines`, timestamp, sender_id: "rivet", mentions: [], ...extra,
});
const snapshotOf = (messages, extra = {}) => ({
  ...fixture, earlier: null, images: {}, people: {}, members, messages, ...extra,
});

// --- Table checks in a fixed time zone, including DST transitions ---

test("date lines follow device days, locales, hidden rows, clock changes, earlier pages and grouping", async () => {
  const { feedEntries, joinPage } = await load("feed.js");
  const linesOf = (items, options = {}) => feedEntries(items, { timeZone: ZONE, locale: "en-US", ...options })
    .map(({ item, dateLine, follows }) => [item.seq, dateLine?.label ?? null, follows]);

  // All UTC instants below are interpreted in America/Chicago (CST = UTC-6, CDT = UTC-5).
  const cases = [
    ["one message on its own day gets a date line above it",
      [msg(1, utc(2026, 12, 30, 18, 0))], {},
      [[1, "Wednesday, 12/30/2026", false]]],
    ["device time zone splits across local midnight even when UTC is one day, and breaks grouping",
      [msg(1, utc(2026, 12, 31, 5, 59)), msg(2, utc(2026, 12, 31, 6, 1)), msg(3, utc(2026, 12, 31, 6, 3))], {},
      [[1, "Wednesday, 12/30/2026", false], [2, "Thursday, 12/31/2026", false], [3, null, true]]],
    ["a pending post from yesterday at the live end does not repeat yesterday's line",
      [msg(1, utc(2026, 12, 31, 5, 59)), msg(2, utc(2026, 12, 31, 6, 1)),
        msg(3, utc(2026, 12, 31, 5, 59, 30))], { grouped: false },
      [[1, "Wednesday, 12/30/2026", false], [2, "Thursday, 12/31/2026", false], [3, null, false]]],
    ["direct room also resets follows after a date line",
      [msg(1, utc(2026, 12, 31, 5, 59)), msg(2, utc(2026, 12, 31, 6, 1)), msg(3, utc(2026, 12, 31, 8, 0))],
      { grouped: false },
      [[1, "Wednesday, 12/30/2026", false], [2, "Thursday, 12/31/2026", false], [3, null, true]]],
    ["days without messages, unshown acknowledgements and unknown kinds leave no date line",
      [
        msg(1, utc(2026, 12, 27, 18, 0), { kind: "working", text: "On it." }),
        msg(2, utc(2026, 12, 28, 18, 0)),
        msg(3, utc(2026, 12, 29, 18, 0), { kind: "card", text: "Unshown." }),
        msg(4, utc(2026, 12, 30, 18, 0)),
        msg(5, utc(2026, 12, 30, 18, 1), { kind: "working", text: "On it." }),
        msg(6, utc(2026, 12, 30, 18, 2)),
      ], {},
      [[2, "Monday, 12/28/2026", false], [4, "Wednesday, 12/30/2026", false], [6, null, true]]],
    ["a shown note gets its day line; removing the sole message of a day leaves no line",
      [msg(1, utc(2026, 12, 29, 18, 0), { kind: "note", mentions: ["moss"] }), msg(3, utc(2026, 12, 31, 18, 0))], {},
      [[1, "Tuesday, 12/29/2026", false], [3, "Thursday, 12/31/2026", false]]],
    ["browser language controls date order and keeps a four-digit year (de-DE)",
      [msg(1, utc(2026, 12, 30, 18, 0))], { locale: "de-DE" },
      [[1, "Mittwoch, 30.12.2026", false]]],
    ["browser language controls date order and keeps a four-digit year (en-GB)",
      [msg(1, utc(2026, 12, 30, 18, 0))], { locale: "en-GB" },
      [[1, "Wednesday, 30/12/2026", false]]],
    ["DST spring-forward day (23 hours in America/Chicago): 23:30 CDT stays on Sunday, 00:05 CDT starts Monday",
      [
        msg(1, utc(2026, 3, 8, 6, 30)),  // 00:30 CST
        msg(2, utc(2026, 3, 8, 8, 30)),  // 03:30 CDT (after 02:00 jump)
        msg(3, utc(2026, 3, 9, 4, 30)),  // 23:30 CDT (still Sunday)
        msg(4, utc(2026, 3, 9, 5, 5)),   // 00:05 CDT (Monday, 23h 35m after seq 1)
      ], {},
      [[1, "Sunday, 3/8/2026", false], [2, null, false], [3, null, false], [4, "Monday, 3/9/2026", false]]],
    ["DST fall-back day (25 hours in America/Chicago): repeated hour and 23:30 CST stay on Sunday",
      [
        msg(1, utc(2026, 11, 1, 5, 30)), // 00:30 CDT
        msg(2, utc(2026, 11, 1, 6, 30)), // 01:30 CDT
        msg(3, utc(2026, 11, 1, 7, 30)), // 01:30 CST (repeated hour)
        msg(4, utc(2026, 11, 2, 5, 30)), // 23:30 CST (24h after seq 1, still Sunday)
        msg(5, utc(2026, 11, 2, 6, 5)),  // 00:05 CST (Monday)
      ], {},
      [[1, "Sunday, 11/1/2026", false], [2, null, false], [3, null, false], [4, null, false], [5, "Monday, 11/2/2026", false]]],
    ["prepending earlier messages of the same day moves the date line above the first one without duplicating it",
      joinPage(
        { messages: [msg(10, utc(2026, 12, 30, 20, 0)), msg(11, utc(2026, 12, 30, 21, 0))], earlier: 10, images: {}, people: {} },
        { messages: [msg(8, utc(2026, 12, 29, 20, 0)), msg(9, utc(2026, 12, 30, 15, 0)), msg(10, utc(2026, 12, 30, 20, 0))],
          earlier: null, images: {}, people: {} },
      ).messages, {},
      [[8, "Tuesday, 12/29/2026", false], [9, "Wednesday, 12/30/2026", false], [10, null, false], [11, null, false]]],
  ];

  for (const [label, items, options, expected] of cases) {
    assert.deepEqual(linesOf(items, options), expected, label);
  }
});

// --- Browser checks ---

async function withRoom(run, { viewport = { width: 1280, height: 720 }, locale = "en-US", timezoneId = ZONE,
  history, search } = {}) {
  const { serveApp } = require("./web_source.js");
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const context = await browser.newContext({ viewport, locale, timezoneId });
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        constructor(url) { super(); this.url = url; window.testStream = this; }
        close() {}
      };
    });
    await page.route(`${origin}/**`, route => {
      const url = new URL(route.request().url());
      if (url.pathname === "/api/sessions") {
        return route.fulfill({ json: { site: { name: "Example site" }, sessions: [desk] } });
      }
      if (url.pathname === "/api/room/summary") {
        return route.fulfill({ json: { room_generation: fixture.room_generation, last_seq: 0, member_count: 2 } });
      }
      if (url.pathname === "/api/room/history" && history) {
        return route.fulfill({ json: history(url.searchParams) });
      }
      if (url.pathname === "/api/search" && search) {
        return route.fulfill({ json: search(url.searchParams) });
      }
      return serveApp(route, url.pathname);
    });
    await page.goto(`${origin}/#s=desk`, { waitUntil: "load" });
    await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
    const emit = data => page.evaluate(value => window.testStream.dispatchEvent(
      new MessageEvent("snapshot", { data: JSON.stringify(value) })), data);
    await run({ page, emit });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

const topOf = (page, seq) => page.locator(`.feed [data-seq="${seq}"]`).evaluate(node => node.getBoundingClientRect().top);
const scrollFeedTo = (page, value) => page.locator(".feed").evaluate((node, top) => new Promise(resolve => {
  if (node.scrollTop === top) return resolve();
  node.addEventListener("scroll", () => requestAnimationFrame(resolve), { once: true });
  node.scrollTop = top;
}), value);

// The promises a date line keeps in a browser, once for the room and once for the chat of one agent: the list that
// holds the lines, the row the first line ends at, and the boxes that must never scroll sideways.
const PLACES = {
  room: { list: ".feed", edge: '.feed .message[data-kind="message"] > .body', overflow: ["html", ".room", ".feed"] },
  chat: { list: ".events", edge: '.events [data-message-id="e1"]', overflow: ["html", ".history", ".events"] },
};

// A screen reader reads each date once: role=separator with aria-label and an aria-hidden visual span.
const a11yOf = (page, place) => page.locator(`${place.list} .date-line`).evaluateAll(nodes => nodes.map(node => ({
  role: node.getAttribute("role"),
  label: node.getAttribute("aria-label"),
  visibleChildHidden: node.firstElementChild?.getAttribute("aria-hidden"),
  unhiddenText: [...node.childNodes].filter(child => child.nodeType === 3 || child.getAttribute?.("aria-hidden") !== "true")
    .map(child => child.textContent).join(""),
})));

// The first date line beside the row it stands above: its look, its two side lines, and the boxes around it.
const lookOf = (page, place) => page.evaluate(({ list, edge, overflow }) => {
  const line = document.querySelector(`${list} .date-line`);
  const span = line.querySelector("span");
  const message = document.querySelector(edge);
  const probe = document.createElement("span");
  probe.style.color = "var(--muted)";
  probe.style.backgroundColor = "var(--line)";
  line.parentElement.append(probe);
  const expected = { color: getComputedStyle(probe).color, line: getComputedStyle(probe).backgroundColor };
  probe.remove();
  const range = document.createRange();
  range.selectNodeContents(span);
  const style = getComputedStyle(line);
  const left = getComputedStyle(line, "::before");
  const right = getComputedStyle(line, "::after");
  const lineBox = line.getBoundingClientRect();
  const messageBox = message.getBoundingClientRect();
  return {
    display: style.display,
    color: style.color,
    expectedColor: expected.color,
    fontSize: parseFloat(style.fontSize),
    leftLine: { width: parseFloat(left.width), height: parseFloat(left.height), color: left.backgroundColor },
    rightLine: { width: parseFloat(right.width), height: parseFloat(right.height), color: right.backgroundColor },
    expectedLineColor: expected.line,
    leftDelta: Math.abs(lineBox.left - messageBox.left),
    rightDelta: Math.abs(lineBox.right - messageBox.right),
    spanRects: range.getClientRects().length,
    overflow: overflow.filter(sel => {
      const node = document.querySelector(sel);
      return node.scrollWidth > node.clientWidth;
    }),
  };
}, place);

function assertLook(metrics, textSize, expectedFontPx) {
  assert.equal(metrics.display, "flex", textSize);
  assert.equal(metrics.color, metrics.expectedColor, `${textSize}: muted text color`);
  assert.ok(Math.abs(metrics.fontSize - expectedFontPx) <= 0.5, `${textSize}: ${metrics.fontSize}`);
  assert.equal(metrics.leftLine.color, metrics.expectedLineColor, textSize);
  assert.equal(metrics.rightLine.color, metrics.expectedLineColor, textSize);
  assert.equal(metrics.leftLine.height, 1, textSize);
  assert.equal(metrics.rightLine.height, 1, textSize);
  assert.ok(metrics.leftLine.width > 0 && metrics.rightLine.width > 0, `${textSize}: lines remain visible`);
  assert.ok(metrics.leftDelta <= 1 && metrics.rightDelta <= 1, `${textSize}: lines end at message edges`);
  assert.equal(metrics.spanRects, 1, `${textSize}: date does not wrap`);
  assert.deepEqual(metrics.overflow, [], `${textSize}: no sideways scroll`);
}

for (const [width, height] of [[390, 844], [1280, 720]]) {
  browserTest(`at ${width}x${height} date lines align with messages, scale without wrapping on 390 px, break groups and never scroll sideways`,
    async () => {
      await withRoom(async ({ page, emit }) => {
        await emit(snapshotOf([
          msg(1, utc(2026, 12, 29, 18, 0), { kind: "working", text: "On it." }),
          msg(2, utc(2026, 12, 31, 5, 59), { text: "Last line before midnight." }),
          msg(3, utc(2026, 12, 31, 6, 1), { text: "First line after midnight." }),
          msg(4, utc(2026, 12, 31, 6, 3), { text: "Same agent two minutes later." }),
        ]));
        await page.locator('.feed [data-seq="4"]').waitFor();

        assert.deepEqual(await page.locator(".feed .date-line").allTextContents(), ["Wednesday, 12/30/2026", "Thursday, 12/31/2026"]);
        assert.deepEqual(await a11yOf(page, PLACES.room), [
          { role: "separator", label: "Wednesday, 12/30/2026", visibleChildHidden: "true", unhiddenText: "" },
          { role: "separator", label: "Thursday, 12/31/2026", visibleChildHidden: "true", unhiddenText: "" },
        ]);
        // After a date line the same agent shows its face and name again; two minutes later on the same day it groups.
        assert.equal(await page.locator('.feed [data-seq="3"]').getAttribute("data-follows"), null);
        assert.equal(await page.locator('.feed [data-seq="3"] .face').isVisible(), true);
        assert.equal(await page.locator('.feed [data-seq="3"] .name').isVisible(), true);
        assert.notEqual(await page.locator('.feed [data-seq="4"]').getAttribute("data-follows"), null);
        assert.equal(await page.locator('.feed [data-seq="4"] .face').count(), 0);

        for (const [textSize, expectedFontPx] of [["standard", 13], ["extra-large", 19.5]]) {
          await page.evaluate(size => { document.documentElement.dataset.textSize = size; }, textSize);
          assertLook(await lookOf(page, PLACES.room), textSize, expectedFontPx);
        }
      }, { viewport: { width, height } });
    });
}

browserTest("a wide direct room shows the reader's face and name after a date line", async () => {
  await withRoom(async ({ page, emit }) => {
    const own = { role: "user", sender_id: "operator", text: "Hello." };
    await emit(snapshotOf([
      msg(1, utc(2026, 12, 31, 5, 59), own),
      msg(2, utc(2026, 12, 31, 6, 1), own),
      msg(3, utc(2026, 12, 31, 6, 2), own),
    ], { room: { ...fixture.room, form: "direct" }, members: members.slice(0, 1) }));
    await page.locator('.room[data-form="direct"] .feed [data-seq="3"]').waitFor();
    for (const part of [".face", ".name"]) {
      assert.equal(await page.locator(`.feed .date-line + [data-seq="2"] ${part}`).isVisible(), true);
      assert.equal(await page.locator(`.feed [data-seq="3"] ${part}`).isVisible(), false);
    }
  });
});

browserTest("the browser language sets the date order in the page", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(snapshotOf([msg(1, utc(2026, 12, 30, 18, 0))]));
    await page.locator('.feed [data-seq="1"]').waitFor();
    assert.deepEqual(await page.locator(".feed .date-line").allTextContents(), ["Mittwoch, 30.12.2026"]);
  }, { locale: "de-DE", timezoneId: ZONE });
});

browserTest("Earlier messages moves the day line and keeps the reader's place, in the feed and in a search window",
  async () => {
    // Seq 40..44 on Dec 29, seq 45..59 on Dec 30. Live feed starts at 50..59; search window starts at 50..59 too.
    const olderPage = [
      ...Array.from({ length: 5 }, (_, index) => msg(40 + index, utc(2026, 12, 29, 18, index))),
      ...Array.from({ length: 5 }, (_, index) => msg(45 + index, utc(2026, 12, 30, 14, index))),
    ];
    const laterPage = Array.from({ length: 12 }, (_, index) => msg(50 + index, utc(2026, 12, 30, 20, index)));
    const livePage = Array.from({ length: 12 }, (_, index) => msg(80 + index, utc(2026, 12, 31, 18, index)));
    const pages = {
      80: { messages: Array.from({ length: 8 }, (_, index) => msg(72 + index, utc(2026, 12, 31, 14, index))), earlier: null, images: {}, people: {} },
      62: { messages: laterPage, earlier: 50, images: {}, people: {} },
      50: { messages: olderPage, earlier: null, images: {}, people: {} },
    };
    await withRoom(async ({ page, emit }) => {
      await emit(snapshotOf(livePage, { earlier: 80 }));
      await page.locator('.feed [data-seq="91"]').waitFor();
      assert.deepEqual(await page.locator(".feed .date-line").allTextContents(), ["Thursday, 12/31/2026"]);

      // Live feed: scroll to top, load older messages of the same day (12/31), verify one line above seq 72 and place kept.
      await scrollFeedTo(page, 0);
      const liveBefore = await topOf(page, 80);
      await page.locator(".feed .earlier").click();
      await page.locator('.feed [data-seq="72"]').waitFor({ state: "attached" });
      assert.deepEqual(await page.locator(".feed .date-line").allTextContents(), ["Thursday, 12/31/2026"]);
      const firstAfterLive = await page.locator(".feed > .date-line + .message").getAttribute("data-seq");
      assert.equal(firstAfterLive, "72", "date line moved above the new first message of the day");
      assert.ok(Math.abs(await topOf(page, 80) - liveBefore) <= 2, "reader keeps place in live feed");

      // Search result window: open seq 55 (12/30 afternoon), then load earlier messages (12/29 + 12/30 morning).
      await page.locator("#rail-search input").fill("Message 55");
      await page.locator("#rail-search .search-result").first().click();
      await page.waitForFunction(() => document.querySelector("[data-found]")?.dataset.seq === "55");
      assert.deepEqual(await page.locator(".feed .date-line").allTextContents(), ["Wednesday, 12/30/2026"]);

      await scrollFeedTo(page, 0);
      const winBefore = await topOf(page, 50);
      await page.locator(".feed .earlier").click();
      await page.locator('.feed [data-seq="40"]').waitFor({ state: "attached" });
      assert.deepEqual(await page.locator(".feed .date-line").allTextContents(),
        ["Tuesday, 12/29/2026", "Wednesday, 12/30/2026"]);
      const starts = await page.locator(".feed > .date-line + .message").evaluateAll(nodes => nodes.map(node => node.dataset.seq));
      assert.deepEqual(starts, ["40", "45"], "one line per day in the window, moved above the first message of 12/30");
      assert.ok(Math.abs(await topOf(page, 50) - winBefore) <= 2, "reader keeps place in search window");
    }, {
      history: params => pages[params.get("before")] ?? { messages: [], earlier: null, images: {}, people: {} },
      search: () => ({
        results: [{ chat: "desk", id: laterPage[5].id, at: "62", role: "assistant",
          before: "", match: "Message 55", after: "", timestamp: laterPage[5].timestamp }],
        more: false, unread: [],
      }),
    });
  });

browserTest("an open page crossing midnight draws the new day's line and drops it if the row is removed", async () => {
  await withRoom(async ({ page, emit }) => {
    const beforeMidnight = msg(1, utc(2026, 12, 31, 5, 58), { text: "Good night." });
    const afterMidnight = msg(2, utc(2026, 12, 31, 6, 1), { text: "Good morning." });
    await emit(snapshotOf([beforeMidnight]));
    await page.locator('.feed [data-seq="1"]').waitFor();
    assert.deepEqual(await page.locator(".feed .date-line").allTextContents(), ["Wednesday, 12/30/2026"]);

    await emit(snapshotOf([beforeMidnight, afterMidnight]));
    await page.locator('.feed [data-seq="2"]').waitFor();
    assert.deepEqual(await page.locator(".feed .date-line").allTextContents(),
      ["Wednesday, 12/30/2026", "Thursday, 12/31/2026"]);
    assert.equal(await page.locator('.feed [data-seq="2"] .face').isVisible(), true);
    assert.equal(await page.locator('.feed [data-seq="2"] .name').isVisible(), true);

    await emit(snapshotOf([beforeMidnight]));
    await page.locator('.feed [data-seq="2"]').waitFor({ state: "detached" });
    assert.deepEqual(await page.locator(".feed .date-line").allTextContents(), ["Wednesday, 12/30/2026"]);
  });
});

// --- The chat of one agent in a browser ---

const chatMsg = (id, timestamp, role = "assistant", extra = {}) =>
  ({ id, kind: "message", role, text: `Message ${id}`, timestamp, ...extra });
const chatSession = { id: "kite", label: "Kite", provider: "claude", kind: "session", send: true };
const chatSnapshot = (events, extra = {}) => ({ status: "Connected", send: true, generation: "demo", pending: [], events, ...extra });

async function withChat(run, { viewport = { width: 1280, height: 720 }, locale = "en-US", timezoneId = ZONE, history } = {}) {
  const { serveApp } = require("./web_source.js");
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const context = await browser.newContext({ viewport, locale, timezoneId });
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        constructor(url) { super(); this.url = url; window.testStream = this; }
        close() {}
      };
    });
    await page.route(`${origin}/**`, route => {
      const url = new URL(route.request().url());
      if (url.pathname === "/api/sessions") {
        return route.fulfill({ json: { site: { name: "Example site" }, sessions: [chatSession] } });
      }
      if (url.pathname === "/api/history" && history) {
        return route.fulfill({ json: history(url.searchParams) });
      }
      return serveApp(route, url.pathname);
    });
    await page.goto(`${origin}/#s=kite`, { waitUntil: "load" });
    await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
    const emit = data => page.evaluate(value => window.testStream.dispatchEvent(
      new MessageEvent("snapshot", { data: JSON.stringify(value) })), data);
    await run({ page, emit });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

for (const [width, height] of [[390, 844], [1280, 720]]) {
  browserTest(`at ${width}x${height} the chat date lines end at the messages, scale without wrapping on 390 px and never scroll sideways`,
    async () => {
      await withChat(async ({ page, emit }) => {
        await emit(chatSnapshot([
          chatMsg("e1", utc(2026, 12, 29, 18, 0), "user"),
          chatMsg("e2", utc(2026, 12, 31, 5, 59)),   // Wednesday 12/30, 23:59 in the zone
          chatMsg("e3", utc(2026, 12, 31, 6, 1)),    // Thursday 12/31, 00:01
          chatMsg("e4", utc(2026, 12, 31, 6, 3), "user"),
        ]));
        await page.locator('.events [data-message-id="e4"]').waitFor();

        assert.deepEqual(await page.locator(".events .date-line").allTextContents(),
          ["Tuesday, 12/29/2026", "Wednesday, 12/30/2026", "Thursday, 12/31/2026"]);
        const lines = page.locator(".events > .date-line");
        assert.equal(await lines.locator("button").count(), 0);
        assert.equal(await page.locator(".events > .date-line:is([data-message-id], [data-activity-id], [tabindex])").count(), 0);
        assert.deepEqual(await a11yOf(page, PLACES.chat), [
          { role: "separator", label: "Tuesday, 12/29/2026", visibleChildHidden: "true", unhiddenText: "" },
          { role: "separator", label: "Wednesday, 12/30/2026", visibleChildHidden: "true", unhiddenText: "" },
          { role: "separator", label: "Thursday, 12/31/2026", visibleChildHidden: "true", unhiddenText: "" },
        ]);

        for (const [textSize, expectedFontPx] of [["standard", 13], ["extra-large", 19.5]]) {
          await page.evaluate(size => { document.documentElement.dataset.textSize = size; }, textSize);
          assertLook(await lookOf(page, PLACES.chat), textSize, expectedFontPx);
        }
      }, { viewport: { width, height } });
    });
}

browserTest("Earlier messages in the chat moves the day line above the first row of the day and keeps the reader's place",
  async () => {
    // Live rows e50..e73 on Dec 31 (Thursday), enough to fill the page. The older page holds e39 on Dec 29
    // (Tuesday) and e40..e49 on Dec 30 (Wednesday) and Dec 31 morning (Thursday), so the Thursday line moves
    // above e45, the first row of that day.
    const live = Array.from({ length: 24 }, (_, index) => chatMsg(`e${50 + index}`, utc(2026, 12, 31, 20, index), index % 2 ? "assistant" : "user"));
    await withChat(async ({ page, emit }) => {
      const views = [
        ["live chat", () => emit(chatSnapshot(live, { earlier: "e50" }))],
        ["search window", () => page.evaluate(async rows => {
          const { getState } = await import("/core/store.js");
          const { renderEvents } = await import("/messages/ui-messages.js");
          const state = getState().chats.kite;
          state.found = { events: rows, earlier: "e50", week: false };
          renderEvents(state);
        }, live)],
      ];
      for (const [view, open] of views) {
        await open();
        await page.locator('.events [data-message-id="e61"]').waitFor();
        const lines = page.locator(".events > .date-line");
        assert.deepEqual(await lines.allTextContents(), ["Thursday, 12/31/2026"], view);
        await page.locator(".history").evaluate(node => { node.scrollTop = 0; });
        const first = page.locator('.events [data-message-id="e50"]');
        const top = node => node.getBoundingClientRect().top;
        const before = await first.evaluate(top);
        await page.locator(".events .load-earlier").click();
        await page.locator('.events [data-message-id="e39"]').waitFor({ state: "attached" });
        const starts = await page.locator(".events > .date-line + .message")
          .evaluateAll(nodes => nodes.map(node => node.dataset.messageId));
        assert.deepEqual(starts, ["e39", "e40", "e45"], view);
        assert.deepEqual(await lines.allTextContents(),
          ["Tuesday, 12/29/2026", "Wednesday, 12/30/2026", "Thursday, 12/31/2026"], view);
        assert.ok(Math.abs(await first.evaluate(top) - before) <= 2, view);
      }
    }, {
      history: () => ({
        events: [
          chatMsg("e39", utc(2026, 12, 29, 18, 0), "user"),
          ...Array.from({ length: 5 }, (_, index) => chatMsg(`e${40 + index}`, utc(2026, 12, 30, 14, index))),
          ...Array.from({ length: 5 }, (_, index) => chatMsg(`e${45 + index}`, utc(2026, 12, 31, 12, index), "user")),
        ],
        earlier: null, week: false,
      }),
    });
  });
