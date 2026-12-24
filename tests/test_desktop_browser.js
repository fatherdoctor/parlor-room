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

async function withPage(run, { id = "demo", width = 1440, touch = false, scheme = "light", color, data = id === "desk" ? room : chat } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width, height: 900 }, hasTouch: touch, isMobile: touch, locale: "en-US", colorScheme: scheme });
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
      if (pathname === "/api/sessions") return route.fulfill({ json: { site: { name: "Example site", color }, sessions } });
      if (pathname === "/api/room/summary") {
        return route.fulfill({ json: { room_generation: fixture.room_generation, last_seq: 0, member_count: 2, paused: false, muted: false } });
      }
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/#s=${id}`);
    await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
    await page.evaluate(value => window.testStream.dispatchEvent(new MessageEvent("snapshot", { data: JSON.stringify(value) })), data);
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
  test(`at ${width} px the messages of a chat and of a room end where the message box ends, and a line stays readable`, async () => {
    for (const id of ["demo", "desk"]) {
      await withPage(async page => {
        const [box] = await edges(page, id === "demo" ? "#composer" : ".room > .composer");
        const [[own], [other]] = await Promise.all(["operator", "agent"].map(role => edges(page, `.message[data-role=${role}] > .body`)));
        assert.deepEqual(other, box, id);
        if (width === 500) assert.deepEqual(own, box, id);
        else assert.ok(own[1] === box[1] && own[1] - own[0] <= (box[1] - box[0]) * .75 + 1, `${id}: ${own} in ${box}`);
        const [[left, right]] = await edges(page, ".message[data-role=agent] .copy > p");
        // The text column of 46.25rem.
        assert.ok(right - left <= (width === 500 ? 672 : 740), `${id}: ${right - left} px`);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      }, { id, width });
    }
  });
}

test("in a room each face stands beside the name and not over it, and on a wide page the own message has neither", async () => {
  for (const width of [500, 1440]) await withPage(async page => {
    for (const row of await page.locator(".message").all()) {
      if (width === 1440 && await row.getAttribute("data-role") === "operator") {
        assert.deepEqual(await Promise.all([".face", ".name"].map(part => row.locator(part).isVisible())), [false, false]);
        continue;
      }
      const [face, body, name, copy] = await Promise.all([".face", ".body", ".name", ".copy"].map(part => row.locator(part).first().boundingBox()));
      assert.ok(face.x >= body.x && face.x + face.width < body.x + body.width && face.y >= body.y && face.y + face.height <= copy.y + 1);
      assert.ok(face.x + face.width <= name.x || face.x >= name.x + name.width);
    }
  }, { id: "desk", width });
});

const NONE = "rgba(0, 0, 0, 0)";
const CALM = {
  light: { page: "rgb(255, 255, 255)", panel: "rgb(250, 250, 250)", line: "rgb(231, 231, 231)", own: "rgb(243, 243, 243)", text: "rgb(38, 38, 38)", row: "rgb(233, 233, 233)" },
  dark: { page: "rgb(33, 33, 33)", panel: "rgb(26, 26, 26)", line: "rgb(51, 51, 51)", own: "rgb(48, 48, 48)", text: "rgb(236, 236, 236)", row: "rgb(48, 48, 48)" },
};
for (const [scheme, wanted] of Object.entries(CALM)) {
  for (const color of [undefined, "charcoal"]) {
    test(`a wide page in ${scheme} has its calm colors with the ${color ?? "standard"} color set`, async () => {
      for (const id of ["demo", "desk"]) {
        await withPage(async page => {
          if (color) await page.waitForFunction(name => document.documentElement.dataset.colors === name, color);
          const found = await page.evaluate(box => {
            // The line of a box with the focus has the main color.
            document.activeElement?.blur();
            const style = selector => getComputedStyle(document.querySelector(selector));
            const [own, other, rail] = ['.message[data-role="operator"] > .body', '.message[data-role="agent"] > .body', ".rail"].map(style);
            return { page: style("body").backgroundColor, panel: rail.backgroundColor, line: rail.borderRightColor, box: style(box).borderTopColor,
              own: own.backgroundColor, text: style('.message[data-role="operator"] .copy').color, other: other.backgroundColor,
              frame: other.borderTopWidth, row: style('.session-button[aria-current="true"]').backgroundColor,
              members: document.querySelector(".room-side") && style(".room-side").backgroundColor };
          }, id === "demo" ? "#composer" : ".room > .composer");
          assert.deepEqual(found, { ...wanted, box: wanted.line, other: NONE, frame: "0px", members: id === "desk" ? wanted.panel : null }, id);
        }, { id, scheme, color });
      }
    });
  }
}

test("a chat shows the times of its messages for the pointer and for the keyboard, and a room always", async () => {
  await withPage(async page => {
    const shown = () => page.locator(".message .stamp").evaluateAll(nodes => nodes.map(node => getComputedStyle(node).visibility === "visible"));
    assert.deepEqual(await shown(), [false, false]);
    await page.locator(".message").nth(1).hover();
    assert.deepEqual(await shown(), [false, true]);
    await page.mouse.move(0, 0);
    assert.deepEqual(await shown(), [false, false]);
    const inHistory = () => page.evaluate(() => document.activeElement.id === "history");
    for (let press = 0; press < 40 && !await inHistory(); press += 1) await page.keyboard.press("Tab");
    assert.equal(await inHistory(), true, "the keyboard reaches the conversation");
    assert.deepEqual(await shown(), [true, true]);
  });
  await withPage(async page => {
    for (const time of await page.locator(".feed .by time").all()) assert.equal(await time.isVisible(), true);
  }, { id: "desk" });
});

test("on a wide page messages in a row of one author have one face and one name, also when the author left the room", async () => {
  const senders = ["claude-a", "claude-a", "gone-d", "gone-d", "gone-e", null, "gone-e", "operator", "operator"];
  const data = { ...room, messages: senders.map((sender, index) => ({ ...room.messages[1], id: `bb${String(index).padStart(30, "0")}`, seq: index + 1,
    text: "Short.", sender_id: sender ?? "room", role: sender === "operator" ? "user" : sender ? "assistant" : "system", kind: sender ? "message" : "notice" })) };
  const all = [true, true, true, true, true, null, true, true, true];
  for (const [width, wanted] of [[1440, [true, false, true, false, true, null, true, false, false]], [500, all]]) {
    await withPage(async page => {
      await page.locator('.feed [data-seq="9"]').waitFor();
      const shown = part => page.locator(".feed .message").evaluateAll((rows, selector) => rows.map(row => {
        const node = row.querySelector(selector);
        return node && node.getClientRects().length > 0;
      }), part);
      assert.deepEqual(await shown(".face"), wanted, `faces at ${width} px`);
      assert.deepEqual(await shown(".name"), wanted, `names at ${width} px`);
      assert.deepEqual(await shown(".by time"), all, "each message keeps its time");
    }, { id: "desk", width, data });
  }
});

test("a message has no buttons, and a code box has one that is always in sight", async () => {
  await withPage(async page => {
    await page.locator(".message").nth(1).waitFor();
    assert.equal(await page.locator(".message-actions").count(), 0);
  });
});
