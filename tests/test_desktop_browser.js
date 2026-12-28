// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// A one-on-one chat and a room on a wide screen. All names are invented.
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
        if (width === 500 || id === "desk") assert.deepEqual(own, box, id);
        else assert.ok(own[1] === box[1] && own[1] - own[0] <= (box[1] - box[0]) * .75 + 1, `${id}: ${own} in ${box}`);
        const [[left, right]] = await edges(page, ".message[data-role=agent] .copy > p");
        // The text column of 46.25rem.
        assert.ok(right - left <= (width === 500 ? 672 : 740), `${id}: ${right - left} px`);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      }, { id, width });
    }
  });
}

test("in a room each face stands beside the name and not over it, also at the own message", async () => {
  for (const width of [500, 1440]) await withPage(async page => {
    for (const row of await page.locator(".message").all()) {
      assert.deepEqual(await Promise.all([".face", ".name"].map(part => row.locator(part).isVisible())), [true, true]);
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
          if (id === "demo") {
            assert.deepEqual(found, { ...wanted, box: wanted.line, other: NONE, frame: "0px", members: null }, id);
            return;
          }
          // A room has bubbles: the gray ground of the look for an agent, and a tint of the main color for the person.
          const { own, ...rest } = found, { own: gray, ...calm } = wanted;
          assert.deepEqual(rest, { ...calm, box: wanted.line, other: gray, frame: "1px", members: wanted.panel }, id);
          assert.ok(![gray, wanted.page, NONE].includes(own), `the own message stands apart: ${own}`);
          const ratios = await page.evaluate(() => {
            const pen = Object.assign(document.createElement("canvas"), { width: 1, height: 1 }).getContext("2d", { willReadFrequently: true });
            const light = value => {
              pen.fillStyle = value;
              pen.fillRect(0, 0, 1, 1);
              const [red, green, blue] = [...pen.getImageData(0, 0, 1, 1).data].map(part =>
                part / 255 <= .04045 ? part / 255 / 12.92 : ((part / 255 + .055) / 1.055) ** 2.4);
              return .2126 * red + .7152 * green + .0722 * blue;
            };
            return [...document.querySelectorAll(".feed .message > .body")].flatMap(body => [".name", "time", ".copy"].map(part => {
              const [low, high] = [getComputedStyle(body).backgroundColor, getComputedStyle(body.querySelector(part)).color]
                .map(light).sort((a, b) => a - b);
              return (high + .05) / (low + .05);
            }));
          });
          assert.ok(ratios.length === 6 && ratios.every(ratio => ratio >= 4.5), `readable text in each bubble: ${ratios}`);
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

test("a direct room keeps the face at the right on a phone and the narrow own message on a wide page", async () => {
  const direct = { ...room, room: { ...room.room, form: "direct" }, members: room.members.slice(0, 1) };
  await withPage(async page => {
    const [[left, right]] = await edges(page, ".room > .composer");
    const [[own], [other]] = await Promise.all(["operator", "agent"].map(role => edges(page, `.message[data-role=${role}] > .body`)));
    assert.deepEqual(other, [left, right]);
    assert.ok(own[1] === right && own[1] - own[0] <= (right - left) * .75 + 1, `${own} in ${left},${right}`);
    const grounds = await page.locator(".message > .body").evaluateAll(nodes => nodes.map(node => getComputedStyle(node).backgroundColor));
    assert.deepEqual(grounds, [CALM.light.own, NONE]);
  }, { id: "desk", data: direct });
  await withPage(async page => {
    const own = '.room[data-form="direct"] .message[data-role="operator"]';
    const [[left, right], [name, nameEnd], [time, timeEnd], [face, faceEnd]] = await Promise.all(
      [".body", ".name", "time", ".face"].map(async part => (await edges(page, `${own} ${part}`))[0]));
    assert.ok(left < name && name - left < 30 && name < nameEnd && nameEnd <= time);
    assert.ok(time < timeEnd && timeEnd < face && face < faceEnd && faceEnd < right);
  }, { id: "desk", data: direct, width: 390, touch: true });
});

test("room groups keep one face and name, and each message shows its time at both widths", async () => {
  // The sender, the seconds, the text, and whether the message starts a group.
  const cases = [
    ["claude-a", 0, "Short.", true],
    ["claude-a", 10, "First line.\nSecond line.\n\nAnother paragraph.", false],
    ["claude-a", 60, long, false],
    ["claude-a", 420, "Short.", true],
    ["gone-d", 421, "Short.", true],
    ["gone-d", 422, "Short.", false],
    ["gone-e", 423, "Short.", true],
    [null, 424, "Short.", null],
    ["gone-e", 425, "Short.", true],
    ["operator", 426, "Short.", true],
    ["operator", 427, long, false],
  ];
  const data = { ...room, messages: cases.map(([sender, offset, text], index) => ({ ...room.messages[1],
    id: `bb${String(index).padStart(30, "0")}`, seq: index + 1, timestamp: at + offset, text,
    sender_id: sender ?? "room", role: sender === "operator" ? "user" : sender ? "assistant" : "system",
    kind: sender ? "message" : "notice" })) };
  for (const [width, touch] of [[1440, false], [390, true]]) {
    await withPage(async page => {
      const messages = page.locator(".feed .message");
      await messages.nth(cases.length - 1).waitFor();
      const shown = part => messages.evaluateAll((rows, selector) => rows.map(row => {
        const node = row.querySelector(selector);
        return node ? getComputedStyle(node).clipPath === "none" && node.getClientRects().length > 0
          : row.dataset.kind === "notice" ? null : false;
      }), part);
      assert.deepEqual(await shown(".face"), cases.map(row => row[3]), `faces at ${width} px`);
      assert.deepEqual(await shown(".name"), cases.map(row => row[3]), `names at ${width} px`);
      assert.deepEqual(await shown("time"), cases.map(() => true), `visible times at ${width} px`);
      const rows = await messages.evaluateAll(nodes => nodes.map(row => {
        const body = row.querySelector(".body"), copy = body.querySelector(".copy");
        const range = document.createRange();
        const walker = document.createTreeWalker(copy, NodeFilter.SHOW_TEXT);
        const lines = [];
        for (let node = walker.nextNode(); node; node = walker.nextNode()) {
          range.selectNodeContents(node);
          for (const rect of range.getClientRects()) if (rect.width && rect.height) lines.push(rect.toJSON());
        }
        return { body: body.getBoundingClientRect().toJSON(), time: body.querySelector("time").getBoundingClientRect().toJSON(),
          copy: copy.getBoundingClientRect().toJSON(), lines, fill: getComputedStyle(body).backgroundColor };
      }));
      const [first, multiline, timed, next] = rows;
      const inside = timed.body.top - multiline.body.bottom, between = next.body.top - timed.body.bottom;
      assert.ok(inside > 0 && Math.abs(inside * 4 - between) <= 1, `${inside} and ${between} at ${width} px`);
      assert.equal(multiline.lines.length, 3);
      assert.equal(first.copy.left, timed.copy.left);
      for (const [index, [sender, , text, starts]] of cases.entries()) {
        if (!sender) continue;
        const { body, time, copy, lines, fill } = rows[index], name = `message ${index} at ${width} px`;
        assert.notEqual(fill, NONE, name);
        assert.ok(time.right <= body.right && time.left > body.left + body.width / 2, `${name}: the time is at the right`);
        if (starts) {
          assert.ok(time.bottom <= copy.top + 1, `${name}: in the line of the name`);
          continue;
        }
        assert.ok(time.top < lines[0].bottom && time.bottom > lines[0].top, `${name}: in the first line`);
        if (text === long) assert.ok(lines.length > 1, `${name}: a long text`);
        for (const line of [copy, ...lines]) assert.ok(line.right <= time.left, `${name}: no text under the time`);
      }
    }, { id: "desk", width, touch, data });
  }
});

test("a message has no buttons, and a code box has one that is always in sight", async () => {
  await withPage(async page => {
    await page.locator(".message").nth(1).waitFor();
    assert.equal(await page.locator(".message-actions").count(), 0);
  });
});

// The one quiet row of facts under the message box: as wide as the box, one reading size, no frame around a fact, a
// small line icon before each, and the work of the project at the left with the session at the right. Below 44.0625rem there
// is no such row: a chat keeps its one line, and a room keeps its head. Every name here is invented.
const QUIET_CONTEXT = { project: "Kestrel", branch: "feature/tide", model: "claude-opus-5-6", effort: "high",
  permission_mode: "acceptEdits" };
// The row shows the words the provider gives, as the Connection details dialog shows them.
const CHAT_FACTS = [["start", "Kestrel"], ["start", "feature/tide"], ["end", "claude-opus-5-6"], ["end", "high"],
  ["end", "Accepts edits"]];
// A name that no width has room for: the row stays one row, and the words at the right keep their place.
const LONG_BRANCH = `feature/${"long-name-".repeat(9)}`;
const LONG_FACTS = CHAT_FACTS.map(([side, word]) => [side, word === "feature/tide" ? LONG_BRANCH : word]);
const ROOM_FACTS =[["start", "2 agents"], ["start", "wakes on a mention"], ["end", "Open Mon–Fri 09:00–17:00 UTC"]];
const OPEN_WINDOW = { days: [0, 1, 2, 3, 4], start: "09:00", end: "17:00", zone: "UTC" };

// What the row draws: its facts, its place and its size, the icon of each fact, how many lines the facts stand on, and
// the first fact's frame and label. A chat keeps the
// words of a label out of sight, so the words of a fact are the value of the fact. `reach` is how far the last fact
// falls short of the right edge inside the row's padding: the fact of the right end stands at that end, so it is none.
const quietRow = (page, selector) => page.locator(selector).evaluate(node => {
  const [first] = node.children;
  const icons = Array.from(node.children, item => {
    const icon = item.querySelector("svg");
    const { width, height, right } = icon.getBoundingClientRect();
    const text = (item.querySelector(".chip-value") ?? item.querySelector(".fact-words")).getBoundingClientRect();
    return { size: [Math.round(width), Math.round(height)], before: right <= text.left,
      ink: getComputedStyle(icon).stroke, hidden: icon.getAttribute("aria-hidden") };
  });
  const label = first.querySelector(".chip-label");
  const words = item => (item.querySelector(".chip-value") ?? item).textContent.trim();
  const { x, width } = node.getBoundingClientRect();
  const last = node.children[node.children.length - 1].getBoundingClientRect();
  return { facts: Array.from(node.children, item => [item.dataset.side, words(item)]),
    reach: Math.round(last.right - (x + width - parseFloat(getComputedStyle(node).paddingRight))),
    place: [Math.round(x), Math.round(width)], size: getComputedStyle(node).fontSize, ink: getComputedStyle(node).color,
    icons, lines: new Set(Array.from(node.children, item => {
      const { top, bottom } = item.getBoundingClientRect();
      return Math.round((top + bottom) / 2);
    })).size, frame: getComputedStyle(first).borderTopWidth,
    corner: getComputedStyle(first).borderTopLeftRadius,
    label: label ? getComputedStyle(label).position : null };
});
const boxPlace = (page, selector) => page.locator(selector).evaluate(node => {
  const { x, width } = node.getBoundingClientRect();
  return [Math.round(x), Math.round(width)];
});

for (const [name, id, row, box, facts, label, data] of [
  ["a chat", "demo", "#composer-context", "#composer", CHAT_FACTS, "absolute", { ...chat, context: QUIET_CONTEXT }],
  ["a chat with a long branch", "demo", "#composer-context", "#composer", LONG_FACTS, "absolute",
    { ...chat, context: { ...QUIET_CONTEXT, branch: LONG_BRANCH } }],
  ["a room", "desk", ".room-facts", ".room > .composer", ROOM_FACTS, null,
    { ...room, policy: { ...room.policy, window: OPEN_WINDOW } }],
]) {
  test(`under the message box of ${name} one quiet row of facts stands on a wide page`, async () => {
    for (const width of [1440, 720, 704]) {
      await withPage(async page => {
        const wide = width >= 705;
        assert.equal(await page.locator(row).isVisible(), wide, `${id} at ${width} px`);
        if (!wide) {
          // A phone keeps the one line of a chat; a room has no row of its own.
          assert.equal(await page.locator(".phone-context button").isVisible(), id === "demo", id);
          return;
        }
        const [found, place] = await Promise.all([quietRow(page, row), boxPlace(page, box)]);
        assert.deepEqual(found.facts, facts, `${id} at ${width} px`);
        assert.deepEqual(found.place, place, `${id}: the row is as wide as the box`);
        assert.equal(found.size, "12px", `${id}: one reading size, 0.75rem`);
        assert.equal(found.lines, 1, `${id} at ${width} px: the facts stand on one line`);
        for (const icon of found.icons) {
          assert.deepEqual(icon, { size: [14, 14], before: true, ink: found.ink, hidden: "true" },
            `${id}: a small icon in the color of the row stands before each fact`);
        }
        assert.equal(found.frame, "0px", `${id}: no frame around a fact`);
        assert.equal(found.corner, "0px", `${id}: and no round corner`);
        assert.equal(found.label, label, `${id}: the words of the label reach a screen reader alone`);
        // The fact of the right end stands at that end: the last fact reaches the right edge inside the row's padding.
        assert.ok(Math.abs(found.reach) <= 2, `${id}: the fact of the right end stands at that end, off by ${found.reach} px`);
        if (id === "desk") {
          // The box keeps a small space above the row, not the space it would keep below itself with no row under it.
          const gap = await page.evaluate(([from, to]) => {
            document.activeElement?.blur();
            return document.querySelector(to).getBoundingClientRect().top - document.querySelector(from).getBoundingClientRect().bottom;
          }, [box, row]);
          assert.ok(gap < 7, `desk: the box keeps a small space above the row, not ${gap} px`);
        }
      }, { id, width, data });
    }
  });
}
