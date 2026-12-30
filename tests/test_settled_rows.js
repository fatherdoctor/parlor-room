// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The browser skips the settled messages of a long chat that are out of sight, and the text does not move for it.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const said = (id, role, text) => ({ id, kind: "message", role, text });
const old = Array.from({ length: 30 }, (_, index) => [
  said(`q${index}`, "user", `Question ${index}`),
  said(`a${index}`, "assistant", `Answer ${index}. ${"Some words of a long answer. ".repeat(index % 7 * 8)}\n\n- one\n- two`),
]).flat();
const asked = said("ask", "user", "The last question");
const reply = text => said("reply", "assistant", text);

async function openChat(browser) {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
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
    const file = new URL(route.request().url()).pathname;
    if (file === "/api/sessions") {
      return route.fulfill({ json: { sessions: [{ id: "demo", label: "Demo chat", provider: "claude", kind: "session" }] } });
    }
    return serveApp(route, file);
  });
  await page.goto(origin);
  await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
  return page;
}

// A few frames, in which the page measures its rows.
const settle = page => page.evaluate(async () => {
  for (let frame = 0; frame < 6; frame++) await new Promise(resolve => requestAnimationFrame(resolve));
});

async function emit(page, events) {
  await page.evaluate(data => window.testStream.dispatchEvent(new MessageEvent("snapshot", { data: JSON.stringify(data) })),
    { status: "Working", controls: { active: true }, send: false, generation: "demo", pending: [], events });
  await settle(page);
}

const row = id => `#events > [data-message-id="${id}"]`;
const styleOf = (page, selector) => page.locator(selector).evaluate(node => {
  const style = getComputedStyle(node);
  return [style.contentVisibility, style.containIntrinsicSize];
});

async function check(page, places) {
  for (const [selector, settled] of places) {
    const [visibility, size] = await styleOf(page, selector);
    assert.equal(visibility, settled ? "auto" : "visible", selector);
    if (settled) assert.match(size, /^auto 120px auto [\d.]+px$/, selector);
    else assert.equal(size, "none", selector);
  }
}

// The height of each row as it is, and as it is with all of its content laid out.
const heights = page => page.evaluate(() => {
  const read = () => [...document.querySelectorAll("#events > .message")].map(node => node.getBoundingClientRect().height);
  const now = read();
  const style = document.createElement("style");
  style.textContent = "#events > .message { content-visibility: visible !important; }";
  document.head.append(style);
  const full = read();
  style.remove();
  return [now, full];
});

async function checkHeights(page, what) {
  const [now, full] = await heights(page);
  assert.equal(now.length, full.length);
  for (const [index, height] of now.entries()) assert.ok(Math.abs(height - full[index]) <= 1, `${what}, row ${index}: ${height}, ${full[index]}`);
}

test("only settled rows are skipped, and a reader keeps the place", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await openChat(browser);
    await emit(page, [...old, asked, reply("Working on it")]);
    const wrappers = [["#history", false], ["#events", false]];
    await check(page, [...wrappers, [row("q0"), true], [row("a0"), true], [row("a29"), false], [row("ask"), false], [row("reply"), false]]);
    // Far above the end, the words are not laid out, and the row has its height all the same.
    await page.waitForFunction(selector => !document.querySelector(selector).checkVisibility({ contentVisibilityAuto: true }), `${row("a0")} .copy`);
    await checkHeights(page, "at the end");

    // The reader is in the middle while the reply grows: each part of it draws the list again.
    const top = () => page.locator(row("a12")).evaluate(node => node.getBoundingClientRect().top);
    await page.locator(row("a12")).evaluate(node => node.scrollIntoView());
    await settle(page);
    const before = await top();
    await emit(page, [...old, asked, reply("Working on it, and more")]);
    assert.ok(Math.abs(await top() - before) <= 1, `the text moved from ${before} to ${await top()}`);
    await check(page, [...wrappers, [row("a0"), true], [row("reply"), false]]);

    // Another width breaks the lines elsewhere.
    await page.setViewportSize({ width: 330, height: 844 });
    await settle(page);
    await checkHeights(page, "at another width");

    // The time of a tapped row can hang over its edge, where a skipped row is cut.
    await page.locator(row("a12")).evaluate(node => node.classList.add("show-actions"));
    await check(page, [[row("a12"), false], [row("a0"), true]]);
  } finally {
    await browser.close();
  }
});

test("the last 20 rows are never skipped, so a reply can grow above messages that were sent after it", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await openChat(browser);
    const later = Array.from({ length: 5 }, (_, index) => said(`more${index}`, "user", `One more thing ${index}`));
    for (const text of ["Working on it", "Working on it, and more"]) {
      await emit(page, [...old, asked, reply(text), ...later]);
      const settled = await page.locator("#events > .message").evaluateAll(
        rows => rows.map(node => getComputedStyle(node).contentVisibility === "auto"));
      assert.equal(settled.length, 67);
      assert.deepEqual(settled, settled.map((_, index) => index < 47));
      await check(page, [[row("reply"), false]]);
    }
  } finally {
    await browser.close();
  }
});
