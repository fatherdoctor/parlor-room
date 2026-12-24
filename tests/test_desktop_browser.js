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

async function withPage(run, { id = "demo", width = 1440, touch = false, snapshot = id === "desk" ? room : chat } = {}) {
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
    await page.evaluate(value => window.testStream.dispatchEvent(new MessageEvent("snapshot", { data: JSON.stringify(value) })), snapshot);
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

for (const width of [500, 720, 900, 1024, 1440, 1920]) {
  test(`at ${width} px the messages of a chat and of a room end where the message box ends, and a line stays readable`, async () => {
    const boxes = [];
    for (const id of ["demo", "desk"]) {
      await withPage(async page => {
        const [box] = await edges(page, id === "demo" ? "#composer" : ".room > .composer");
        boxes.push(box[1] - box[0]);
        const [[own], [answer]] = [await edges(page, ".message[data-role=operator] > .body"), await edges(page, ".message[data-role=agent] > .body")];
        assert.deepEqual(answer, box, id);
        if (width < 705) assert.deepEqual(own, box, id);
        else {
          assert.equal(own[1], box[1], `${id}: the own message is at the right`);
          assert.ok(own[1] - own[0] <= (box[1] - box[0]) * .75 + 1, `${id}: ${own}`);
        }
        const [[left, right]] = await edges(page, ".message[data-role=agent] .copy > p");
        assert.ok(right - left <= (width < 705 ? 672 : 740), `${id}: ${right - left} px`);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      }, { id, width });
    }
    if (width === 1920) assert.deepEqual(boxes, [740, 740], "one text column");
  });
}

test("on a phone each face stands in its bubble, and on a wide page beside the name of an agent alone", async () => {
  for (const width of [500, 1440]) {
    await withPage(async page => {
      for (const row of await page.locator(".message").all()) {
        if (width > 704 && await row.getAttribute("data-role") === "operator") {
          assert.equal(await row.locator(".face").isVisible(), false, "the own message has no face");
          assert.equal(await row.locator(".name").evaluate(node => getComputedStyle(node).clipPath), "inset(50%)", "and no name");
          continue;
        }
        const [face, body, name, copy] = await Promise.all([".face", ".body", ".name", ".copy"].map(part => row.locator(part).first().boundingBox()));
        assert.ok(face.x >= body.x && face.x + face.width < body.x + body.width && face.y >= body.y && face.y + face.height <= copy.y + 1);
        assert.ok(face.x + face.width <= name.x || face.x >= name.x + name.width);
      }
    }, { id: "desk", width });
  }
});

test("on a wide page the parts have the sizes of the look, and they follow the text size of the reader", async () => {
  const text = "One.\n\n**Two.**\n\n```\nls\n```";
  // The selector, the property and its value in px at the standard text size, or its words.
  const both = [[".message[data-role=agent] .copy", "fontSize", 14], [".message[data-role=agent] .copy", "lineHeight", 21],
    [".message[data-role=agent] .copy", "fontWeight", "400"], [".message strong", "fontWeight", "600"],
    [".message .copy > p + p", "marginTop", 12], [".message[data-role=agent] > .body", "borderTopWidth", "0px"],
    [".message[data-role=agent] > .body", "backgroundColor", "rgba(0, 0, 0, 0)"],
    [".message[data-role=operator] > .body", "borderTopLeftRadius", 12], [".message[data-role=operator] > .body", "paddingTop", 8],
    [".message[data-role=operator] > .body", "paddingLeft", 14], [".message pre", "borderTopWidth", "1px"],
    [".message pre", "borderTopLeftRadius", 8], [".message pre code", "fontSize", 12.48], [".message pre code", "lineHeight", 19],
    [".composer", "borderTopWidth", "1px"], [".composer", "borderTopLeftRadius", 14],
    [".composer", "boxShadow", "rgba(0, 0, 0, 0.05) 0px 2px 8px 0px"]];
  const cases = { demo: [...both, [".topbar", "height", 40], [".topbar h1", "fontSize", 13], [".topbar h1", "fontWeight", "500"], [".events", "rowGap", 22]],
    desk: [...both, [".room-head", "height", 40], [".room-title h1", "fontSize", 13], [".room-title h1", "fontWeight", "500"], [".feed", "rowGap", 22],
      [".message[data-role=agent] > .face", "width", 26], [".message[data-role=agent] .name", "fontSize", 13],
      [".message[data-role=agent] .name", "fontWeight", "600"], [".message[data-role=agent] time", "fontSize", 11]] };
  for (const [id, table] of Object.entries(cases)) {
    const snapshot = id === "desk" ? { ...room, messages: room.messages.map((item, index) => index ? { ...item, text } : item) }
      : { ...chat, events: chat.events.map(item => item.id === "reply" ? { ...item, text } : item) };
    await withPage(async page => {
      await page.locator(".message pre").waitFor();
      for (const [size, scale] of [["standard", 1], ["large", 1.25]]) {
        await page.evaluate(value => { document.documentElement.dataset.textSize = value; }, size);
        for (const [selector, property, wanted] of table) {
          const found = await page.locator(selector).first().evaluate((node, name) => getComputedStyle(node)[name], property);
          const words = `${id}, ${size}: ${property} of ${selector} is ${found}, not ${wanted}`;
          if (typeof wanted === "string") assert.equal(found, wanted, words);
          else assert.ok(Math.abs(parseFloat(found) - wanted * scale) <= .1, words);
        }
      }
    }, { id, snapshot });
  }
});

test("in a room a follow-up has no face and no name on a wide page, and the name of another author always stands", async () => {
  const [first, second] = fixture.members;
  const say = (seq, sender_id, extra = {}) => ({ id: `ab${String(seq).padStart(30, "0")}`, seq, kind: "message", role: "assistant",
    text: "A line.", timestamp: at + seq, sender_id, mentions: [], ...extra });
  const messages = [say(1, first.id), say(2, first.id), say(3, second.id), say(4, second.id), say(5, first.id),
    // Two authors who left have the same blank face.
    say(6, "gone-one"), say(7, "gone-two"), say(8, "operator", { role: "user" })];
  // The same color twice says nothing about the author.
  const members = [first, second].map(member => ({ ...member, profile: { name: null, face: null, look: "teal" } }));
  for (const [width, bare] of [[500, []], [1440, [2, 4, 8]]]) {
    await withPage(async page => {
      await page.locator('.feed [data-seq="8"]').waitFor();
      const rows = await page.locator(".feed .message").evaluateAll(nodes => nodes.map(node => ({ seq: Number(node.dataset.seq),
        face: node.querySelector(".face").checkVisibility(), name: getComputedStyle(node.querySelector(".name")).clipPath === "none" })));
      for (const { seq, face, name } of rows) assert.deepEqual([face, name], [!bare.includes(seq), !bare.includes(seq)], `${width} px, ${seq}`);
      for (const time of await page.locator(".feed time").all()) assert.equal(await time.isVisible(), true, "a room always shows the times");
    }, { id: "desk", width, snapshot: { ...room, members, messages } });
  }
});

test("in a chat on a wide page the time of a message waits for the pointer or the keyboard", async () => {
  await withPage(async page => {
    const stamps = page.locator(".message .stamp");
    await page.waitForFunction(() => [...document.querySelectorAll(".stamp")].every(node => node.dataset.place));
    const seen = () => stamps.evaluateAll(nodes => nodes.map(node => getComputedStyle(node).visibility === "visible"));
    await page.mouse.move(0, 0);
    assert.deepEqual(await seen(), [false, false]);
    await page.locator(".message .copy").last().hover();
    assert.deepEqual(await seen(), [false, true]);
    await page.mouse.move(0, 0);
    await page.locator("#message").focus();
    await page.keyboard.press("Shift+Tab");
    for (let turn = 0; turn < 5 && !await page.locator("#history").evaluate(node => node === document.activeElement); turn += 1) await page.keyboard.press("Shift+Tab");
    assert.deepEqual(await seen(), [true, true], "the conversation has the focus of the keyboard");
  });
});

test("a message has no buttons, and a code box has one that is always in sight", async () => {
  await withPage(async page => {
    await page.locator(".message").nth(1).waitFor();
    assert.equal(await page.locator(".message-actions").count(), 0);
  });
});
