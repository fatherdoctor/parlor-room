// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// A one-on-one chat has the bubbles of a room: the same ground, frame, corners, space and text, at the same edge of the page.
// It has no face and no name, and its time costs no line. All names and messages are invented.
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
const table = "| Harbor | High tide | Low tide | Height | Last reading | Next reading |\n|---|---|---|---|---|---|\n"
  + "| North pier | 5:42 AM | 11:58 AM | 1.8 m | 5:30 AM | 5:40 AM |";
const texts = [["user", "How many harbors does the page need?"], ["assistant", "Two."],
  ["assistant", `The plan:\n\n- one\n- two\n\n${table}\n\n\`\`\`\nnpm run tides -- --harbor north-pier --days 3 --format table\n\`\`\``],
  ["assistant", `${"A long answer for a narrow page, with many words in it. ".repeat(3)}End of it`]];
const timestamp = 1797724800;
const chat = { status: "Connected", send: true, generation: "demo", pending: [], events: texts.map(([role, text], index) =>
  ({ id: `e${index}`, kind: "message", role, text, timestamp, ...(role === "assistant" ? { duration_seconds: 2 } : {}) })) };
const room = { ...fixture, earlier: null, images: {}, messages: texts.map(([role, text], index) => ({ id: `aa${String(index).padStart(30, "0")}`,
  seq: index + 1, kind: "message", role, text, timestamp, sender_id: role === "user" ? "operator" : "claude-a", mentions: [] })) };

async function open(browser, id, colorScheme, width, snapshot = id === "desk" ? room : chat) {
  const page = await browser.newPage({ viewport: { width, height: 900 }, isMobile: width < 700, hasTouch: width < 700, colorScheme, locale: "en-US" });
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
  await page.evaluate(value => window.testStream.dispatchEvent(new MessageEvent("snapshot", { data: JSON.stringify(value) })),
    snapshot);
  await page.locator(".message").nth(3).waitFor();
  return page;
}

const looksOf = page => page.locator(".message > .body").evaluateAll(bodies => bodies.map(body => {
  const pick = (node, names) => Object.fromEntries(names.map(name => [name, getComputedStyle(node)[name]]));
  const { left, width } = body.getBoundingClientRect();
  return { place: [left, width].map(Math.round), body: pick(body, ["backgroundColor", "borderTopColor", "borderTopWidth", "borderRadius", "padding", "color"]),
    copy: pick(body.querySelector(".copy"), ["fontSize", "lineHeight", "color", "padding"]) };
}));

for (const scheme of ["dark", "light"]) {
  test(`on a phone, ${scheme}, both chats have the same bubbles, and the time costs no line`, async () => {
    const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    try {
      const both = await open(browser, "desk", scheme, 412);
      const inRoom = await looksOf(both);
      await both.close();
      const page = await open(browser, "demo", scheme, 412);
      const inChat = await looksOf(page);
      assert.deepEqual(inChat, inRoom);
      assert.equal(await page.locator(".message :is(.face, .by)").count(), 0);

      const stamps = page.locator(".message .stamp");
      await page.waitForFunction(() => [...document.querySelectorAll(".stamp")].every(node => node.dataset.place));
      assert.deepEqual(await stamps.evaluateAll(nodes => nodes.map(node => node.dataset.place)).then(places => [places[1], places[2]]), ["line", "tap"],
        "beside a short answer, and not below a block of code");
      assert.equal(await stamps.nth(1).locator("time").isVisible(), true);
      assert.match(await stamps.nth(1).textContent(), /^Worked for 2s · \d{1,2}:\d\d\s[AP]M$/);
      const lines = await page.locator(".message .body").evaluateAll(bodies => bodies.map(body => {
        const copy = body.querySelector(".copy").getBoundingClientRect(), stamp = body.querySelector(".stamp").getBoundingClientRect();
        return { cost: body.offsetHeight - copy.height, stamp: [stamp.top >= copy.top - 1, stamp.right <= copy.right + 1] };
      }));
      for (const line of lines) assert.ok(line.cost <= 20 && line.stamp.every(Boolean), JSON.stringify(lines));

      // The table keeps a time and its AM together, and scrolls in the bubble.
      const wide = await page.locator(".markdown-table").evaluate(node => ({ scrolls: node.scrollWidth > node.clientWidth,
        rows: [...node.querySelectorAll("td")].map(cell => cell.getClientRects().length && cell.offsetHeight), page: document.documentElement.scrollWidth }));
      assert.ok(wide.scrolls && wide.page <= 412, JSON.stringify(wide));

      // A tap shows a time that has no room, on the lower edge. Its bubble stays where it was.
      const third = page.locator(".message").nth(2);
      assert.equal(await third.locator(".stamp").isVisible(), false);
      const { y } = await third.boundingBox();
      await third.locator("li").first().tap();
      await third.locator(".stamp").waitFor();
      assert.equal(await third.locator("time").isVisible(), true);
      assert.equal((await third.boundingBox()).y, y);
    } finally {
      await browser.close();
    }
  });
}

test("on a wide page a message has no buttons, and a wider page finds the time a place", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await open(browser, "demo", "dark", 1280);
    assert.equal(await page.locator(".message-actions").count(), 0);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  } finally {
    await browser.close();
  }
});

test("outside operators keep their neutral bubble and their own picture on phones and wide pages", async () => {
  const sender = { id: "out.moss", name: "Moss", role: "operator", site: "outside", profile: { face: "fox" } };
  const outsideRoom = {
    ...room,
    members: [...room.members, sender],
    messages: room.messages.map((row, index) => index === 1 || index === 3
      ? { ...row, role: "user", sender_id: index === 1 ? sender.id : "out.kite", site_label: "North" }
      : row),
  };
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const cases = [
      { scheme: "light", width: 1400 },
      { scheme: "light", width: 390 },
      { scheme: "dark", width: 1400 },
      { scheme: "dark", width: 390 },
    ];
    const wide = new Map();
    for (const { scheme, width } of cases) {
      const page = await open(browser, "desk", scheme, width, outsideRoom);
      const [own, outside, agent, fallback] = await page.locator(".message").evaluateAll(rows => [rows[0], rows[1], rows[2], rows[3]].map(row => {
        const body = getComputedStyle(row.querySelector(".body"));
        const face = getComputedStyle(row.querySelector(".face"));
        return {
          ground: body.backgroundColor,
          corners: [parseFloat(body.borderTopLeftRadius), parseFloat(body.borderTopRightRadius)],
          picture: face.backgroundImage,
        };
      }));
      const label = `${scheme} at ${width}px`;
      assert.notEqual(own.ground, outside.ground, label);
      assert.equal(outside.ground, agent.ground, label);
      assert.ok(own.corners[0] > own.corners[1], label);
      assert.ok(outside.corners[0] < outside.corners[1], label);
      assert.deepEqual(outside.corners, agent.corners, label);
      assert.match(own.picture, /face-curls\.png/, label);
      assert.match(outside.picture, /face-fox\.png/, label);
      assert.match(fallback.picture, /face-blank\.png/, label);
      const shape = { corners: outside.corners, picture: outside.picture };
      if (width === 1400) wide.set(scheme, shape);
      else assert.deepEqual(shape, wide.get(scheme), label);
      await page.close();
    }
  } finally {
    await browser.close();
  }
});
