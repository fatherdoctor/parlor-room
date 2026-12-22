// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The steps of an agent between two bubbles are one quiet line, while it works and after. The turn has the shape of a real
// one: tools, messages to and from colleagues, a notice. All names and texts are invented.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const now = Math.floor(Date.now() / 1000), at = now - 60;
const tool = (id, summary, seconds) => [
  { id, kind: "tool", role: "system", text: `Input of ${id}`, summary, call_id: id, timestamp: at + seconds },
  { id: `${id}-result`, kind: "tool", role: "system", text: `Result of ${id}`, summary: "Tool result", tool_result: true, call_id: id, timestamp: at + seconds + 1 }];
const peer = (id, direction, seconds) => ({ id, kind: "peer", role: "system", text: `Text of ${id}`, summary: "Peer message", direction, timestamp: at + seconds });
const ask = { id: "ask", kind: "message", role: "user", text: "The page of the harbor shows no tide.", timestamp: at };
const steps = [...tool("one", "Bash", 3), ...tool("two", "Read", 6), peer("out", "sent", 9), peer("in-1", "received", 12), peer("in-2", "received", 14),
  { id: "note", kind: "notice", role: "system", text: "<bash-input>date</bash-input>", timestamp: at + 15 }, ...tool("three", "Bash", 20)];
const reply = { id: "reply", kind: "message", role: "assistant", text: "Found it. The feed was silent for an hour.", timestamp: at + 41, duration_seconds: 41 };

async function openChat(browser, width = 412) {
  const page = await browser.newPage({ viewport: { width, height: 815 }, isMobile: true, hasTouch: true });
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
    if (pathname === "/api/sessions") return route.fulfill({ json: { sessions: [{ id: "demo", label: "Demo", provider: "claude", send: true }] } });
    return serveApp(route, pathname);
  });
  await page.goto(`${origin}/#s=demo`);
  await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
  return page;
}

const show = (page, events, working) => page.evaluate(value => window.testStream.dispatchEvent(new MessageEvent("snapshot", { data: JSON.stringify(value) })),
  { status: working ? "Working" : "Connected", generation: "g", send: true, controls: working ? { active: true } : null, turn_started_at: working ? at : null, events, pending: [] });

// What the reader sees: the texts on the line, and where it stands.
const look = page => page.evaluate(() => {
  const seen = node => node.getClientRects().length > 0 && !node.closest(".visually-hidden");
  const box = node => { const { top, bottom, height } = node.getBoundingClientRect(); return { top, bottom, height }; };
  const lines = [...document.querySelectorAll(".activity > summary, #session-status")].filter(seen);
  const bubbles = [...document.querySelectorAll(".message > .body")].map(box);
  return { bubbles, lines: lines.map(node => ({ ...box(node), text: node.id ? node.innerText.replace(/\s+/g, " ").trim()
    : [...node.querySelectorAll(".row-meta")].filter(seen).map(part => part.textContent).join(" ") })), end: document.querySelector("#history").scrollHeight };
});

test("all steps of a turn are one line in one place, from the first second to the reply", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await openChat(browser);
    const looks = [];
    for (const [events, working] of [[[ask], true], [[ask, ...steps.slice(0, 1)], true], [[ask, ...steps.slice(0, 5)], true], [[ask, ...steps], true],
      [[ask, ...steps, reply], true], [[ask, ...steps, reply], false]]) {
      await show(page, events, working);
      await page.waitForTimeout(100);
      looks.push(await look(page));
    }
    const words = looks.map(({ lines }) => lines.map(line => line.text.replace(/· (\dm )?\d+s$/, "· time")));
    assert.deepEqual(words, [["Working · time"], ["Working · Bash · ran 1 tool · time"], ["Working · ran 2 tools · sent 1 message · time"],
      ["Working · ran 3 tools · sent 1 · got 2 · 1 note · time"],
      ["Ran 3 tools · sent 1 · got 2 · 1 note · time", "Working · time"],
      ["Ran 3 tools · sent 1 · got 2 · 1 note · time"]]);
    assert.match(looks[5].lines[0].text, /· 41s$/);
    const [first] = looks;
    for (const { bubbles, lines } of looks) {
      assert.ok(Math.abs(lines[0].top - bubbles[0].bottom - 4) < 0.6, `4px below the bubble: ${lines[0].top - bubbles[0].bottom}`);
      assert.ok(Math.abs(lines[0].height - first.lines[0].height) < 0.6 || lines[0].height < 18, "one line high");
      assert.equal(bubbles[0].top, first.bubbles[0].top, "the text above does not move");
    }
    for (const { end } of looks.slice(1, 4)) assert.ok(Math.abs(end - first.end) <= 1, "the page keeps its height");
    const gap = looks[5].bubbles[1].top - looks[5].bubbles[0].bottom;
    assert.ok(gap <= 28 && gap >= 20, `between two bubbles with a line: ${gap}`);
  } finally {
    await browser.close();
  }
});

test("a tap opens the line, new steps keep it open, and a long line stays one line with its time", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await openChat(browser, 320);
    await show(page, [ask, ...steps.slice(0, 5)], true);
    const summary = page.locator(".activity > summary");
    const box = await summary.boundingBox();
    // The finger may miss the small text by some pixels.
    await page.touchscreen.tap(box.x + 80, box.y - 7);
    await page.getByText("Input of one").waitFor();
    await show(page, [ask, ...steps], true);
    await page.getByText("Text of in-2").waitFor();
    assert.equal(await page.locator(".activity-title").filter({ hasText: "Message from a colleague" }).count(), 2);
    await summary.tap();
    await page.getByText("Text of in-2").waitFor({ state: "hidden" });
    await show(page, [ask, ...steps, reply], false);
    await page.getByText("Found it.").waitFor();
    assert.ok((await summary.boundingBox()).height < 18);
    const time = await page.locator(".activity-time").boundingBox();
    assert.ok(time.x + time.width <= 320 && time.width > 15, "the time is never cut");
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 320);
  } finally {
    await browser.close();
  }
});

test("the longest usual line is not cut on a phone", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await openChat(browser, 360);
    const tools = Array.from({ length: 18 }, (_, index) => tool(`t${index}`, "Bash", index + 1)).flat();
    tools[3].failed = true;
    const many = [...tools, peer("out-1", "sent", 30), peer("out-2", "sent", 31), ...[1, 2, 3].map(index => peer(`in-${index}`, "received", 31 + index))];
    await show(page, [{ ...ask, timestamp: at - 700 }, ...many, { ...reply, timestamp: at + 41, duration_seconds: 741 }], false);
    const line = page.locator(".activity-done");
    assert.equal(await line.textContent(), "1 failed · ran 18 tools · sent 2 · got 3");
    assert.equal(await line.getAttribute("aria-hidden"), "true");
    assert.deepEqual(await page.locator(".activity > summary > .visually-hidden").evaluateAll(list =>
      list.filter(node => getComputedStyle(node).display !== "none").map(node => node.textContent)),
      ["1 failed · ran 18 tools · sent 2 messages · got 3 messages"], "a screen reader hears each noun");
    // The second time with a mark at the bubble above, which takes some of the width.
    for (const mark of [false, true]) {
      if (mark) await page.locator(".message.user").evaluate(node => node.append(Object.assign(document.createElement("span"), { className: "receipt" })));
      const { needs, has } = await line.evaluate(node => ({ needs: node.scrollWidth, has: node.clientWidth }));
      assert.ok(needs <= has, `the words need ${needs} px and have ${has} px`);
    }
    const time = page.locator(".activity-time"), place = await time.boundingBox();
    assert.equal(await time.textContent(), "· 12m");
    assert.ok(place.x + place.width <= 360);
  } finally {
    await browser.close();
  }
});
